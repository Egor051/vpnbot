"""Who installs the security updates: the bot's side — services/package_security.py, its screens and
the automatic runs it steers (docs/packages.md; the host's side: tests/test_pkg_security.py).

* Nobody has chosen: everything as before — the mode, the runs, what is asked of the relays.
* The choice: a superadmin's, stored with its time, main through a confirmed wizard run, the relays
  after it one at a time; a start that failed leaves the old choice. Back to Ubuntu: the admin's own
  mode is in force again.
* A relay that does not answer waits and gets it at a later pass, across a restart, and that is
  told; one that said «no» is asked again a day later; one with an old agent after its update.
* What a host's guard did is told once in every mode and never undone by the bot; a reminder first.
* Without asking the bot installs up to the label the admin allows; 🔴 is told of by default.
* The screens in both languages; an old button opens the plan as it is now; the mode says honestly
  that it does nothing while Ubuntu installs.
"""

from __future__ import annotations

import json
from dataclasses import replace

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_wizard_handlers import Callback, FakeTotp, FakeWizard, fsm, wizard_run
from test_admin_wizard_handlers import Users as People
from test_packages_service import ADMIN, IN_WINDOW, OUT_OF_WINDOW, Relays, Timer, Users, Wizard, World, managed, run_status, summary

from bot import packages_notice_views as nv
from bot import packages_security_views as sv
from bot import packages_views as pv
from bot.fsm.states import TotpStates
from bot.handlers import admin_packages
from bot.totp_gate import DANGEROUS_ACTIONS
from i18n import t, use_locale
from services.errors import InvalidOperation, ServiceError
from services.package_security import (
    AUTO,
    META_SECURITY,
    OWNERS,
    STATES,
    HostSecurity,
    HostState,
    SecurityChoice,
    needs,
    read_choice,
    state_of,
)
from services.packages import META_SETTINGS, PackagesService, PackagesSettings, main_packages, relay_packages
from services.packages_notices import PackagesEvent, PackagesNotice
from services.relay_ssh import RelaySshError
from services.relays import RelayAgentError, _beside_check
from services.service_text import ServiceText

pytestmark = pytest.mark.timeout(30)

NOW = int(IN_WINDOW)
DAY = 86400
RISKS = {"green": 2, "yellow": 1, "red": 1}


def facts(owner: str = "bot", choice: int = NOW, **over: Any) -> dict[str, Any]:
    """security.json of a host, as its agent hands it on."""
    return {"owner": owner, "choice": choice, "since": choice, "due_at": 0, "restored_at": 0, "why": "", "names": [],
            "installed": True, "enabled": owner == "ubuntu", "at": choice, **over}


def relay(relay_id: int, name: str, *, version: str = "20", security: dict[str, Any] | None = None, **over: Any) -> Any:
    data = {**summary(security=4, unattended=security is None or bool(security["enabled"])), "security_risks": RISKS, "risks": RISKS, **over}
    found = managed(relay_id, name, {**data, **({"security": security} if security is not None else {})})
    return replace(found, agent=replace(found.agent, agent_version=version))


class SecRelays(Relays):
    """Relays that carry the choice out: ``answer[id]`` an exception instead."""

    def __init__(self, relays: list[Any]) -> None:
        super().__init__(relays)
        self.answer: dict[int, Exception] = {}
        self.asked: list[tuple[int | None, int, str]] = []

    async def packages_security(self, actor: int | None, relay_id: int, owner: str, choice: int) -> dict[str, Any]:
        self.asked.append((actor, relay_id, owner))
        if relay_id in self.answer:
            raise self.answer[relay_id]
        kept = next(r for r in self.relays if r.id == relay_id).agent.last_status["packages"]
        return {**kept, "security": facts(owner, choice), "unattended": owner == "ubuntu"}

    async def record_packages(self, relay_id: int, kept: dict[str, Any]) -> bool:
        self.relays = [replace(r, agent=replace(r.agent, last_status={"packages": {**kept}})) if r.id == relay_id else r
                       for r in self.relays]
        return await super().record_packages(relay_id, kept)


class SecWizard(Wizard):
    async def start(self, actor: int | None, mode: str, params: dict[str, object] | None = None, **kw: Any) -> Any:
        await super().start(actor, mode, params, **kw)
        return SimpleNamespace(id=len(self.starts), params=dict(params or {}), origin=kw.get("origin", "manual"), phase="execute", state="succeeded")


class SecWorld(World):
    def __init__(self, tmp: Path, relays: list[Any]) -> None:
        super().__init__(tmp)
        self.relays = SecRelays(relays)
        self.relays.tracked = self.tracked
        self.wizard = SecWizard()
        self.restart()

    def restart(self) -> None:
        """The bot again, over the same database."""
        before = self.svc
        self.svc = PackagesService(
            store=self.meta, users=Users(), audit=self.audit,  # type: ignore[arg-type]
            wizard=self.wizard, relays=self.relays, tracked=self.tracked, check_path=self.check,
            reboot_flag=self.flag, reboot_pkgs=self.pkgs, clock=lambda: self.clock[0], timer=Timer())
        self.svc.notify, self.svc.report = before.notify, before.report

    def main_facts(self, *args: Any, **kw: Any) -> None:
        self.check.with_name("security.json").write_text(json.dumps(facts(*args, **kw)), encoding="utf-8")

    async def choose(self, owner: str) -> int:
        """The admin's choice, main's wizard run and the relays' pass; the time of the choice."""
        await self.svc.security.choose(ADMIN, owner, (await self.svc.security.choice()).at)
        await self.settle()
        at = (await self.svc.security.choice()).at
        self.main_facts(owner, at)
        return at

    async def states(self) -> dict[str, str]:
        return {host.name: host.state for host in await self.svc.security.hosts()}


@pytest.fixture
def world(tmp_path: Path) -> SecWorld:
    made = SecWorld(tmp_path, [relay(3, "ru3"), relay(4, "ru4")])
    made.write_check(unattended={"installed": True, "enabled": True, "last_run": "", "runs": []}, checked_at=NOW - DAY)
    return made


# ── nobody has chosen ────────────────────────────────────────────────────────
async def test_until_somebody_chooses_nothing_is_asked_of_anybody(world: SecWorld) -> None:
    await world.mode("manual")
    assert await world.svc.maybe_auto_main() is None
    await world.tick()
    await world.settle()
    assert world.relays.asked == [] and world.wizard.starts == []
    assert (await world.svc.settings()).mode == "manual"
    assert await world.states() == {"main": "ubuntu", "ru3": "ubuntu", "ru4": "ubuntu"}


@pytest.mark.parametrize("raw", [None, "", "{", "[]", '{"owner": "bot"}', '{"owner": "bot", "at": "x"}', '{"owner": 7, "at": -1, "auto": 5, "failed": 3}'])
def test_a_damaged_choice_is_none(raw: str | None) -> None:
    assert read_choice(raw) == SecurityChoice()


async def test_where_ubuntu_is_off_by_hand_the_mode_works_as_before(world: SecWorld) -> None:
    """The one case where «auto security» did something before this choice existed."""
    world.write_check()
    world.relays.relays = [relay(3, "ru3", unattended=False)]
    await world.mode("auto_security")
    await world.svc.maybe_auto_main()
    assert world.wizard.starts[0][2]["scope"] == "security"
    await world.tick()
    assert "upgrade 3 security None" in world.relays.calls


# ── there and back ───────────────────────────────────────────────────────────
async def test_to_the_bot_and_back(world: SecWorld) -> None:
    await world.mode("manual")
    at = await world.choose("bot")
    assert world.wizard.starts == [(ADMIN, "packages", {"owner": "bot", "choice": str(at)}, "manual", True)]
    assert world.relays.asked == [(ADMIN, 3, "bot"), (ADMIN, 4, "bot")]
    assert await world.states() == {"main": "bot", "ru3": "bot", "ru4": "bot"}
    assert (await world.svc.settings()).mode == "auto_security"
    assert json.loads(world.meta.values[META_SETTINGS])["mode"] == "manual", "the admin's own mode is kept"
    main = await world.svc.main()
    assert main is not None and main.unattended is False, "the check is a day old, the change is not"

    later = await world.choose("ubuntu")
    assert later > at and world.wizard.starts[-1][2] == {"owner": "ubuntu", "choice": str(later)}
    assert await world.states() == {"main": "ubuntu", "ru3": "ubuntu", "ru4": "ubuntu"}
    assert (await world.svc.settings()).mode == "manual"
    assert [r["details"]["owner"] for r in world.audit.rows if r["action"] == "packages_security_changed"] == ["bot", "ubuntu"]


async def test_while_the_bot_installs_the_mode_is_not_changed(world: SecWorld) -> None:
    await world.choose("bot")
    with pytest.raises(InvalidOperation) as caught:
        await world.svc.set_mode(ADMIN, "manual")
    assert caught.value.key == "packages_security_mode_locked"
    await world.svc.set_window(ADMIN, 5, 2)
    settings = await world.svc.settings()
    assert (settings.window_start, settings.mode, settings.security.owner) == (5, "auto_security", "bot")
    assert await world.svc.stored_mode() == "manual", "the window's change keeps the admin's mode, not the one in force"


async def test_the_choice_is_a_superadmins_and_of_what_was_shown(world: SecWorld) -> None:
    security = world.svc.security
    with pytest.raises(ServiceError):
        await security.choose(2, "bot", 0)
    with pytest.raises(ServiceError):
        await security.set_auto(2, "all")
    with pytest.raises(InvalidOperation):
        await security.choose(ADMIN, "root", 0)
    with pytest.raises(InvalidOperation):
        await security.set_auto(ADMIN, "red")
    await world.choose("bot")
    with pytest.raises(InvalidOperation) as caught:
        await security.choose(ADMIN, "ubuntu", 0)  # a plan shown before that choice
    assert caught.value.key == "packages_security_stale"
    assert (await security.choice()).owner == "bot" and len(world.wizard.starts) == 1


async def test_a_run_that_does_not_start_leaves_the_old_choice(world: SecWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    async def busy(*a: Any, **kw: Any) -> Any:
        raise ServiceError("уже идёт запуск", key="wizard_busy")

    monkeypatch.setattr(world.wizard, "start", busy)
    with pytest.raises(ServiceError):
        await world.svc.security.choose(ADMIN, "bot", 0)
    await world.settle()
    assert await world.svc.security.choice() == SecurityChoice() and world.relays.asked == []


async def test_a_new_choice_is_later_than_any_a_host_knows(world: SecWorld) -> None:
    """A bot restored from an old backup, or a clock that went back: a host drops an older choice."""
    world.main_facts("bot", NOW + 90 * DAY)
    assert await world.states() == {"main": "bot", "ru3": "ubuntu", "ru4": "ubuntu"}
    assert await world.choose("ubuntu") == NOW + 90 * DAY + 1


async def test_a_run_on_main_that_failed_is_said_and_not_repeated(world: SecWorld) -> None:
    await world.svc.security.choose(ADMIN, "bot", 0)
    await world.settle()
    assert (await world.states())["main"] == "failed"
    world.wizard.running = SimpleNamespace(id=1)
    assert (await world.states())["main"] == "waits", "its run goes on"
    world.wizard.running = None
    assert await world.svc.maybe_auto_main() is None and len(world.wizard.starts) == 1


async def test_a_bot_that_stopped_before_mains_run_starts_it(world: SecWorld) -> None:
    world.meta.values[META_SECURITY] = SecurityChoice("bot", NOW).as_json()
    world.clock[0] = OUT_OF_WINDOW
    run = await world.svc.maybe_auto_main()
    assert run is not None and world.wizard.starts == [(None, "packages", {"owner": "bot", "choice": str(NOW)}, "scheduled", True)]
    assert await world.svc.maybe_auto_main() is None, "once"


async def test_the_report_of_mains_run_names_the_relays(world: SecWorld) -> None:
    world.relays.answer[4] = RelaySshError("нет ответа", key="relay_ssh_timeout")
    await world.svc.security.choose(ADMIN, "bot", 0)
    run = SimpleNamespace(params={"owner": "bot"}, origin="manual", phase="execute", state="succeeded")
    said = await world.wizard.after["packages"](run)
    assert said.splitlines() == [t("packages_security_state_bot", name="ru3"), t("packages_security_state_waits", name="ru4")]
    assert await world.wizard.finished["packages"](SimpleNamespace(**{**run.__dict__, "state": "failed"})) is None


# ── a relay later ────────────────────────────────────────────────────────────
async def test_an_unreachable_relay_waits_and_gets_it_later(world: SecWorld) -> None:
    world.relays.answer[4] = RelaySshError("нет ответа", key="relay_ssh_timeout")
    await world.level("all")
    await world.choose("bot")
    assert await world.states() == {"main": "bot", "ru3": "bot", "ru4": "waits"}
    world.restart()
    await world.tick()
    await world.settle()
    assert world.relays.asked[2:] == [(None, 4, "bot")] and (await world.states())["ru4"] == "waits"

    del world.relays.answer[4]
    await world.tick()
    await world.settle()
    assert (await world.states())["ru4"] == "bot"
    moved = [n for n in world.notices if n.kind == "security_moved"]
    assert [(n.name, n.relay_id, n.owner) for n in moved] == [("ru4", 4, "bot")]
    await world.tick()
    await world.settle()
    assert len(world.relays.asked) == 4, "nothing is left to do"


async def test_a_relay_that_said_no_is_asked_again_a_day_later(world: SecWorld) -> None:
    said = ServiceText("apt still installs", "security_choice_not_effective", {})
    world.relays.answer[3] = RelayAgentError("relay: no", key="relay_agent_refused", params={"error": said})
    await world.choose("bot")
    hosts = {h.name: h for h in await world.svc.security.hosts()}
    assert hosts["ru3"].state == "failed" and hosts["ru3"].error.msg == "security_choice_not_effective"
    world.restart()
    await world.tick()
    await world.settle()
    assert [i for _, i, _ in world.relays.asked] == [3, 4]
    world.clock[0] += DAY
    del world.relays.answer[3]
    await world.tick()
    await world.settle()
    assert (await world.states())["ru3"] == "bot"
    assert (await world.svc.security.choice()).failed == {}


async def test_an_old_agent_gets_it_after_its_update(world: SecWorld) -> None:
    world.relays.relays = [relay(3, "ru3", version="19")]
    await world.choose("bot")
    assert world.relays.asked == [] and (await world.states())["ru3"] == "outdated"
    world.relays.relays = [relay(3, "ru3")]
    await world.tick()
    await world.settle()
    assert (await world.states())["ru3"] == "bot"


async def test_a_new_choice_while_the_relays_are_told(world: SecWorld) -> None:
    """The second one is what every relay ends with."""
    await world.svc.security.choose(ADMIN, "bot", 0)
    await world.svc.security.choose(ADMIN, "ubuntu", (await world.svc.security.choice()).at)
    await world.settle()
    assert set((await world.states()).values()) == {"ubuntu"}


# ── the guard of a host ──────────────────────────────────────────────────────
async def test_what_the_guard_did_is_told_once_and_not_undone(world: SecWorld) -> None:
    at = await world.choose("bot")
    await world.choose("ubuntu")
    at = await world.choose("bot")
    asked = len(world.relays.asked)
    world.relays.relays[0] = relay(3, "ru3", security=facts("ubuntu", at, restored_at=at + 7 * DAY, why="waiting", names=["openssl"]))
    for _ in range(2):
        await world.tick()
        await world.settle()
    assert [n.host.host for n in world.notices if n.kind == "security_back"] == ["ru3"]
    assert (await world.states())["ru3"] == "restored" and len(world.relays.asked) == asked


async def test_the_guard_is_told_of_whoever_installs(world: SecWorld) -> None:
    """The admin chose Ubuntu meanwhile: the news still comes."""
    world.relays.relays = [relay(3, "ru3", security=facts("ubuntu", NOW, restored_at=NOW + 5, why="blind"))]
    assert (await world.svc.settings()).mode == "manual"
    await world.tick()
    assert [n.kind for n in world.notices] == ["security_back"]


@pytest.mark.parametrize(("left", "security", "told"), [
    pytest.param(3 * DAY, 4, False, id="not_yet"), pytest.param(DAY, 4, True, id="soon"), pytest.param(DAY, 0, False, id="installed"),
])
async def test_a_reminder_before_the_guard_acts(world: SecWorld, left: int, security: int, told: bool) -> None:
    at = await world.choose("bot")
    host = relay(3, "ru3", security=facts("bot", at, due_at=int(world.clock[0]) + left))
    host.agent.last_status["packages"]["counts"]["security"] = security
    world.relays.relays[0] = host
    await world.tick()
    await world.tick()
    assert [n.host.host for n in world.notices if n.kind == "security_due"] == (["ru3"] if told else [])


# ── what the bot installs without asking ─────────────────────────────────────
@pytest.mark.parametrize(("auto", "scope"), [("nored", "security-nored"), ("green", "security-green"), ("all", "security")])
async def test_the_automatic_runs_stop_at_the_label(world: SecWorld, auto: str, scope: str) -> None:
    await world.choose("bot")
    assert (await world.svc.security.choice()).auto == "nored", "🔴 is only told of until the admin says otherwise"
    await world.svc.security.set_auto(ADMIN, auto)
    packages = [{"name": n, "from": "1.0", "to": "1.1", "security": True, "kernel": False, "archive": "x", "risk": r, "why": []}
                for n, r in (("curl", "green"), ("openssl", "yellow"), ("libc6", "red"))]
    world.write_check(packages=packages, total=3, risks={"green": 1, "yellow": 1, "red": 1}, checked_at=NOW - DAY)
    world.relays.statuses[3] = world.relays.statuses[4] = [run_status("ok", started_at=int(world.clock[0]))]
    await world.svc.maybe_auto_main()
    assert world.wizard.starts[-1][2]["scope"] == scope and world.wizard.starts[-1][3:] == ("scheduled", True)
    await world.tick()
    assert f"upgrade 3 {scope} None" in world.relays.calls


async def test_only_red_waits_and_no_run_starts(world: SecWorld) -> None:
    await world.choose("bot")
    world.write_check(packages=[{"name": "libc6", "from": "1", "to": "2", "security": True, "kernel": False, "archive": "x", "risk": "red", "why": []}],
                      total=1, risks={"red": 1})
    world.relays.relays = [relay(i, f"ru{i}", security=facts(), security_risks={"red": 2}) for i in (3, 4)]
    assert await world.svc.maybe_auto_main() is None
    await world.tick()
    assert not [c for c in world.relays.calls if c.startswith("upgrade")]


async def test_where_the_guard_acted_the_bot_installs_nothing(world: SecWorld) -> None:
    at = await world.choose("bot")
    world.main_facts("ubuntu", at, restored_at=at + 1, at=at + 1)
    world.relays.relays = [relay(3, "ru3", security=facts("ubuntu", at, restored_at=at + 1))]
    assert await world.svc.maybe_auto_main() is None and len(world.wizard.starts) == 1
    await world.tick()
    assert not [c for c in world.relays.calls if c.startswith("upgrade")]


async def test_a_night_with_nothing_to_install_is_not_repeated(world: SecWorld) -> None:
    """What waits needs a package the label leaves out: a run finds nothing, silently, and the next
    nights do not try again until the updates change."""
    await world.choose("bot")
    world.relays.relays = [relay(3, "ru3", security=facts())]
    world.relays.checks[3] = {}
    started = int(world.clock[0])
    world.relays.upgrade[3] = started
    world.relays.statuses[3] = [run_status("noop", started_at=started, unit="inactive")]
    await world.tick()
    await world.settle()
    assert world.relays.calls.count("upgrade 3 security-nored None") == 1
    assert [r.kind for r in world.reports if r.kind == "done"] == []
    world.clock[0] += DAY
    await world.tick()
    assert world.relays.calls.count("upgrade 3 security-nored None") == 1
    world.relays.relays = [relay(3, "ru3", security=facts(), digest="cccccccccccccccc")]
    await world.tick()
    assert world.relays.calls.count("upgrade 3 security-nored None") == 2


async def test_mains_empty_night_is_not_repeated(world: SecWorld) -> None:
    await world.choose("bot")
    world.write_check(checked_at=NOW - DAY, risks={"green": 3}, selected={"security-nored": 1})
    assert await world.svc.maybe_auto_main() is not None
    run = SimpleNamespace(params={"scope": "security-nored"}, origin="scheduled", phase="plan", state="succeeded")
    assert await world.wizard.after["packages"](run) is None
    world.clock[0] += DAY
    assert await world.svc.maybe_auto_main() is None
    await world.level("all")
    assert await world.wizard.scheduled(run, SimpleNamespace(deviations=[])) is True and world.notices == []


# ── what a relay's summary keeps ─────────────────────────────────────────────
def test_a_check_does_not_forget_who_installs() -> None:
    kept = {"checked_at": 100, "unattended": False, "security": facts("bot", 150), "reboot_skip": {"at": 5}}
    assert _beside_check(kept, {"checked_at": 120, "unattended": True}) == {
        "security": facts("bot", 150), "reboot_skip": {"at": 5}, "unattended": False}
    assert "unattended" not in _beside_check(kept, {"checked_at": 200, "unattended": True}), "a newer check knows better"
    assert _beside_check(kept, {"checked_at": 120, "security": facts("ubuntu", 160)}) == {"reboot_skip": {"at": 5}}
    assert _beside_check(None, {}) == {}


@pytest.mark.parametrize(("choice", "host", "state"), [
    pytest.param(SecurityChoice(), None, "ubuntu", id="never"),
    pytest.param(SecurityChoice("bot", 10), None, "waits", id="to_do"),
    pytest.param(SecurityChoice("bot", 10), HostSecurity("bot", 9), "waits", id="an_older_choice"),
    pytest.param(SecurityChoice("bot", 10), HostSecurity("bot", 10), "bot", id="done"),
    pytest.param(SecurityChoice("bot", 10), HostSecurity("bot", 10, enabled=True), "beaten", id="somebody_switched_it_on"),
    pytest.param(SecurityChoice("bot", 10), HostSecurity("ubuntu", 10, restored_at=20, enabled=True), "restored", id="guard"),
    pytest.param(SecurityChoice("ubuntu", 30), HostSecurity("ubuntu", 10, restored_at=20, enabled=True), "ubuntu", id="guard_and_then_ubuntu"),
    pytest.param(SecurityChoice("ubuntu", 30), None, "ubuntu", id="nothing_to_undo"),
    pytest.param(SecurityChoice("ubuntu", 30), HostSecurity("bot", 10), "waits", id="to_undo"),
    pytest.param(SecurityChoice("ubuntu", 30), HostSecurity("ubuntu", 30), "nobody", id="off_by_hand"),
])
def test_the_state_of_a_host(choice: SecurityChoice, host: HostSecurity | None, state: str) -> None:
    assert state_of(choice, host, unattended=True) == state
    if state == "waits":
        assert needs(choice, host)
        assert state_of(choice, host, unattended=True, outdated=True) == "outdated"
        assert state_of(choice, host, unattended=True, failed=True) == "failed"


# ── the screens ──────────────────────────────────────────────────────────────
def buttons(markup: Any) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row]


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_the_screens_render_in_both_locales(lang: str) -> None:
    hosts = [HostState(f"h{i}", i, state, HostSecurity("bot", 5, due_at=NOW, restored_at=NOW),
                       ServiceText("apt still installs", "security_choice_not_effective", {})) for i, state in enumerate(STATES)]
    with use_locale(lang):
        for owner in OWNERS:
            for auto in AUTO:
                settings = PackagesSettings("auto_security", 3, 2, SecurityChoice(owner, 5, auto))
                screen = sv.security_text(settings, hosts, "ok")
                assert all(host.name in screen for host in hosts) and len(screen) < 4096
                assert sv.plan_text(owner, settings, hosts, "mode")
                assert f"pkg:secok:{owner}:5" in buttons(sv.plan_keyboard(owner, 5))
        for kind in ("security_back", "security_due"):
            for why in ("waiting", "blind"):
                host = relay_packages(relay(3, "ru3", security=facts("ubuntu", 5, restored_at=NOW, due_at=NOW, why=why, names=["openssl"])))
                assert host is not None
                assert "ru3" in nv.notice_text(PackagesNotice(kind, host, PackagesSettings()))
                assert "pkg:sec" in buttons(nv.notice_keyboard(PackagesNotice(kind, host, PackagesSettings())))
        moved = PackagesEvent("security_moved", NOW, "ru3", 3, owner="bot")
        assert "ru3" in nv.notice_text(moved) and "pkg:sec" in buttons(nv.notice_keyboard(moved))
        assert t("dangerous_packages_security") and "packages_security" in DANGEROUS_ACTIONS


def test_the_mode_says_that_it_does_nothing() -> None:
    main = main_packages({"ok": True, "checked_at": NOW, "unattended": {"enabled": True}})
    settings = PackagesSettings("auto_security", 3, 2)
    with use_locale("ru"):
        relays = [(relay(3, "ru3"), relay_packages(relay(3, "ru3")))]
        assert "ничего не делает: security ставит Ubuntu" in pv.packages_text(main, relays, settings)
        relays = [(relay(3, "ru3"), relay_packages(relay(3, "ru3", security=facts())))]
        text = pv.packages_text(main, relays, settings)
        assert "ничего не делает" not in text and "🔒 ставит бот" in text
        assert "ничего не делает" not in pv.packages_text(main, [], PackagesSettings("manual", 3, 2))


def test_a_new_set_of_updates_says_what_the_bot_leaves() -> None:
    host = relay_packages(relay(3, "ru3", security=facts(), security_risks={"green": 2, "yellow": 1, "red": 1}))
    assert host is not None
    bot = PackagesSettings("auto_security", 3, 2, SecurityChoice("bot", 5))
    with use_locale("ru"):
        text = nv.notice_text(PackagesNotice("updates", host, bot))
        assert "Сам поставлю" in text and ": 3." in text and "Сам не поставлю: 1." in text
        text = nv.notice_text(PackagesNotice("updates", host, replace(bot, security=SecurityChoice("bot", 5, "all"))))
        assert ": 4." in text and "Сам не поставлю" not in text


# ── the handlers ─────────────────────────────────────────────────────────────
class Shown(list[tuple[str, Any]]):
    """What the messages became: (text, keyboard)."""


@pytest.fixture
def shown(monkeypatch: pytest.MonkeyPatch) -> Shown:
    made = Shown()

    async def ok(*_: Any) -> bool:
        return True

    async def edit(message: Any, text: str, *, reply_markup: Any = None, **_: Any) -> bool:
        made.append((text, reply_markup))
        return True

    async def answer(callback: Any, text: str | None = None, show_alert: bool | None = None, **_: Any) -> None:
        callback.alerts.append((text, show_alert))

    monkeypatch.setattr(admin_packages, "ensure_private_callback", ok)
    monkeypatch.setattr(admin_packages, "safe_edit_message_text", edit)
    monkeypatch.setattr(admin_packages, "safe_callback_answer", answer)
    return made


class HandlerWizard(FakeWizard):
    """The wizard of the handlers over the world's one, which notes the starts."""

    def __init__(self, world: SecWorld) -> None:
        super().__init__()
        self.world = world

    async def start(self, actor: int | None, mode: str, raw: Any = None, **kw: Any) -> Any:
        await self.world.wizard.start(actor, mode, raw, **kw)
        return wizard_run(mode=mode, params={k: str(v) for k, v in (raw or {}).items()})


def services(world: SecWorld, *, totp: bool = False, superadmin: bool = True) -> Any:
    wizard = HandlerWizard(world)
    world.svc.wizard = wizard  # type: ignore[assignment]
    world.svc.users = People(superadmin)  # type: ignore[assignment]
    return SimpleNamespace(packages=world.svc, wizard=wizard, users=People(superadmin), totp=FakeTotp(totp))


async def test_the_screen_the_plan_and_the_change(world: SecWorld, shown: Shown) -> None:
    svc = services(world)
    await admin_packages.packages_security(Callback("pkg:sec"), svc)  # type: ignore[arg-type]
    text, markup = shown[-1]
    assert t("packages_security_now_ubuntu") in text and "pkg:sec:bot" in buttons(markup) and "pkg:sec:ubuntu" not in buttons(markup)

    await admin_packages.packages_security_plan(Callback("pkg:sec:bot"), svc)  # type: ignore[arg-type]
    text, markup = shown[-1]
    assert t("packages_security_guard") in text and "pkg:secok:bot:0" in buttons(markup)
    assert world.wizard.starts == [], "a plan changes nothing"

    await admin_packages.packages_security_go(Callback("pkg:secok:bot:0"), fsm(), svc)  # type: ignore[arg-type]
    assert [s[2]["owner"] for s in world.wizard.starts] == ["bot"]
    assert (await world.svc.security.choice()).owner == "bot"
    await admin_packages.packages_security_auto(Callback("pkg:seca:green"), fsm(), svc)  # type: ignore[arg-type]
    assert t("packages_security_auto_green") in shown[-1][0] and "pkg:sec:ubuntu" in buttons(shown[-1][1])


@pytest.mark.parametrize("data", ["pkg:secok:bot:0", "pkg:seca:all"])
async def test_the_change_asks_for_the_code(world: SecWorld, shown: Shown, data: str) -> None:
    handler = admin_packages.packages_security_go if "secok" in data else admin_packages.packages_security_auto
    state = fsm()
    await handler(Callback(data), state, services(world, totp=True))  # type: ignore[arg-type]
    assert world.wizard.starts == [] and await world.svc.security.choice() == SecurityChoice()
    assert await state.get_state() == TotpStates.gate_code.state


async def test_an_old_button_opens_the_plan_as_it_is_now(world: SecWorld, shown: Shown) -> None:
    at = await world.choose("bot")
    await admin_packages.packages_security_go(Callback("pkg:secok:bot:0"), fsm(), services(world))  # type: ignore[arg-type]
    assert len(world.wizard.starts) == 1 and (await world.svc.security.choice()).at == at
    assert f"pkg:secok:bot:{at}" in buttons(shown[-1][1])


async def test_only_a_superadmin_reaches_it(world: SecWorld, shown: Shown) -> None:
    svc = services(world, superadmin=False)
    calls: list[tuple[str, Any, bool]] = [
        ("pkg:sec", admin_packages.packages_security, False), ("pkg:sec:bot", admin_packages.packages_security_plan, False),
        ("pkg:secok:bot:0", admin_packages.packages_security_go, True), ("pkg:seca:all", admin_packages.packages_security_auto, True)]
    for data, handler, with_state in calls:
        callback = Callback(data)
        await handler(callback, *((fsm(),) if with_state else ()), svc)
        assert callback.alerts[-1][1] is True, data
    assert list(shown) == [] and world.wizard.starts == [] and await world.svc.security.choice() == SecurityChoice()


async def test_the_mode_button_says_why_it_is_locked(world: SecWorld, shown: Shown) -> None:
    await world.choose("bot")
    callback = Callback("pkg:mode")
    await admin_packages.packages_settings(callback, fsm(), services(world, totp=True))  # type: ignore[arg-type]
    assert list(shown) == [] and callback.alerts == [(t("packages_security_mode_locked"), True)]
