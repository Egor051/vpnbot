"""«⬆️ Обновить все серверы» and the notice of a new release (services/fleet.py, bot/fleet_views.py,
bot/fleet_notifier.py, bot/handlers/admin_fleet.py, docs/fleet-update.md). No network, no SSH."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_fallback_ui import FakeCallback, _callbacks, _fsm
from test_admin_wizard_handlers import wizard_run
from test_relay import ADMIN
from test_relay_admin import MODERATOR
from test_relay_update_follow import DROPPED, FakeBot, Relay, _one_moment, _op, _svc, prod, status  # noqa: F401 — two fixtures
from test_relay_unified import PROGRESS, _agent_v, _patch  # noqa: F401 — _patch: the autouse UI patches

from adapters.bot_releases import INSTALL_HEADING, BotReleases, newest, version_of
from adapters.github_releases import GithubError, Reply
from bot.fleet_notifier import TelegramFleetScreen
from bot.fleet_views import go_data, notice_keyboard, notice_text, plan_text, release_notes, run_keyboard, run_text
from bot.handlers import admin_fleet, admin_relays
from bot.wizard_notifier import TelegramWizardNotifier
from i18n import t, use_locale
from services import fleet as fleet_module
from services.errors import AccessDenied, InvalidOperation, NotFound, ServiceError
from services.fleet import FAIL, GONE, META_NOTICE, META_RUN, FleetError, FleetRun, FleetService, RelayEnd, choice_of, code_of
from services.packages import PackagesService
from services.tracked_ops import TrackedOp, TrackedOps
from services.wizard import StatusSnapshot

pytestmark = pytest.mark.timeout(20)

ROOT = Path(__file__).resolve().parent.parent
AT = (ADMIN, 10)
DAY = 86400
# Three relays: he3 carries the others' traffic, he2 is abroad and idle, ru1 is in Russia.
RU1, HE2, HE3 = 1, 2, 3


class Store:
    def __init__(self) -> None:
        self.meta: dict[str, str] = {}

    async def get_meta(self, key: str) -> str | None:
        return self.meta.get(key)

    async def set_meta(self, key: str, value: str) -> None:
        self.meta[key] = value


class Users:
    async def require_superadmin(self, user: int) -> object:
        if user != ADMIN:
            raise AccessDenied("no")
        return object()


class Relays:
    def __init__(self) -> None:
        self.versions = {RU1: "v3.6.0", HE2: "v3.6.0", HE3: "v3.6.0"}
        self.traffic: dict[int, list[bool | None]] = {}

    async def managed_relays(self) -> list[Any]:
        return [SimpleNamespace(id=i, name=name, external=i != RU1, internal=i == RU1, agent=SimpleNamespace(last_status={
            "checkout": {"describe": self.versions[i]},
        }, agent_version="22")) for i, name in ((RU1, "ru1"), (HE2, "he2"), (HE3, "he3"))]

    async def carrying_relays(self) -> set[int]:
        return {HE3}

    async def packages_traffic(self, relay_id: int) -> bool | None:
        answers = self.traffic.get(relay_id, [True])
        return answers.pop(0) if len(answers) > 1 else answers[0]


class Wizard:
    def __init__(self) -> None:
        self.runs: dict[int, Any] = {}
        self.refuse: ServiceError | None = None

    async def start(self, actor: int | None, mode: str, params: Any = None, **kw: Any) -> Any:
        if self.refuse is not None:
            raise self.refuse
        assert mode == "update" and kw == {"chat_id": ADMIN, "confirmed": True}, "no message of its own: a step of ours"
        run = wizard_run(id=100 + len(self.runs), mode=mode, started_by=actor, message_id=None)
        self.runs[run.id] = run
        return run

    async def active(self) -> Any:
        return next((r for r in self.runs.values() if r.active), None)

    async def get(self, run_id: int) -> Any:
        if run_id not in self.runs:
            raise NotFound("no run")
        return self.runs[run_id]

    def over(self, run_id: int, state: str = "succeeded", mode: str = "update") -> Any:
        self.runs[run_id] = wizard_run(id=run_id, mode=mode, state=state, active=False, started_by=ADMIN, message_id=None, finished_at="t", reported_at="t")
        return self.runs[run_id]


class Clock:
    """The waits of the run end at once."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def now(self) -> float:
        return 0.0

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        self.waits.append(timeout)
        return event.is_set()


class Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def write_best_effort(self, **row: Any) -> None:
        self.rows.append(row)


def release(tag: str, **over: Any) -> dict[str, Any]:
    return {"tag_name": tag, "draft": False, "prerelease": False, "published_at": "2026-12-25T10:00:00Z", "body": "Текст",
            "html_url": f"https://github.com/o/r/releases/tag/{tag}", **over}


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.store, self.relays, self.wizard, self.audit = Store(), Relays(), Wizard(), Audit()
        self.now = 1_800_000_000.0
        self.github: list[dict[str, Any]] | int = [release("v3.7.0")]
        self.ahead: dict[str, int] = {"v3.7.0": 0}
        self.head: str | None = "a" * 40
        self.tag: str | None = "e" * 40
        # Tags nobody made a release for; the typo is one of the repository.
        self.more_tags = {"v.3.1.0": "1" * 40, "v3.6.0": "2" * 40, "v3.8.0-rc1": "3" * 40}
        self.unreadable: Any = None
        self.asked: list[str] = []
        self.packages_run = False
        self.shown: list[str] = []
        self.updated: list[int] = []
        self.ends: dict[int, RelayEnd] = {}
        self.gate: asyncio.Event | None = None
        self.lasts: dict[int, int] = {}
        self.told: list[tuple[str, list[str]]] = []
        self.root = tmp_path
        (tmp_path / "pyproject.toml").write_text('[project]\nversion = "3.6.0"\n', encoding="utf-8")
        self.boot()

    def boot(self) -> FleetService:
        """The bot starts (again): only what is stored is left."""
        self.timer, self.tracked = Clock(), TrackedOps(self.store)  # type: ignore[arg-type]
        self.fleet = FleetService(
            store=self.store, users=Users(), relays=self.relays, wizard=self.wizard, packages=self,  # type: ignore[arg-type]
            releases=BotReleases(lambda: ("o", "r"), self.transport, monotonic=lambda: self.now), tracked=self.tracked,
            audit=self.audit, root=self.root, timer=self.timer, language=self.language, clock=lambda: self.now)  # type: ignore[arg-type]
        self.fleet.update_relay, self.fleet.screen, self.fleet.notify = self.update, self.screen, self.notify
        return self.fleet

    async def language(self, _user: int) -> str | None:
        return None

    async def busy(self) -> bool:
        return self.packages_run

    async def transport(self, url: str, params: Any) -> Reply:
        self.asked.append(url)
        if isinstance(self.github, int):
            return Reply(self.github, None, {})
        if url.endswith("/releases"):
            return Reply(200, self.github, {})
        if url.endswith("/git/ref/heads/main"):
            return Reply(200, {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.head}}, {}) if self.head else Reply(502, None, {})
        if url.endswith("/git/matching-refs/tags/v"):
            tags = {r["tag_name"]: self.tag for r in self.github if self.tag != GONE} | self.more_tags
            return Reply(200, self.unreadable or [{"ref": f"refs/tags/{name}", "object": {"type": "tag", "sha": sha}} for name, sha in tags.items()],
                         {}) if self.tag else Reply(502, None, {})
        base = url.rsplit("/", 1)[1].partition("...")[0]
        return Reply(200, {"ahead_by": self.ahead[base]}, {}) if base in self.ahead else Reply(404, None, {})

    async def update(self, actor: int, relay_id: int, tell: Any) -> RelayEnd:
        assert actor == ADMIN
        self.updated.append(relay_id)
        await tell("тесты", 120, 800)
        if self.gate is not None:
            await self.gate.wait()
        self.now += self.lasts.get(relay_id, 0)
        end = self.ends.get(relay_id, RelayEnd("ok", "v3.7.0"))
        if end.state == "ok":
            self.relays.versions[relay_id] = end.release
        return end

    async def screen(self, run: FleetRun, now: bool) -> int | None:
        self.shown.append(run_text(run))
        return None

    async def notify(self, found: Any, behind: Any) -> None:
        self.told.append((found.tag, [s.name for s in behind]))

    async def start(self, ids: Any = (RU1, HE2, HE3, 0)) -> None:
        await self.fleet.start(ADMIN, ids, "v3.7.0", AT, choice=choice_of(ids))
        await self.settle()

    async def settle(self) -> None:
        task = self.fleet._task
        if task is not None and self.gate is None:
            await task

    async def reached(self, relay_id: int) -> None:
        while relay_id not in self.updated:
            await asyncio.sleep(0)

    async def stop(self) -> None:
        """The bot is stopped."""
        await self.tracked.shutdown()

    async def main_ends(self, state: str = "succeeded") -> None:
        run = await self.wizard.active()
        await self.fleet.wizard_finished(self.wizard.over(run.id, state))
        await self.settle()

    @property
    def run(self) -> FleetRun:
        found = FleetRun.parse(self.store.meta[META_RUN])
        assert found is not None
        return found

    def states(self) -> dict[str, str]:
        return {s.name: s.state for s in self.run.servers}


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# ── the plan ──────────────────────────────────────────────────────────────────


async def test_the_plan_names_the_order_and_what_main_gets_on_top(world: World) -> None:
    world.ahead["v3.7.0"] = 4
    world.relays.versions[RU1] = "v3.7.0"
    plan = await world.fleet.plan(ADMIN)
    assert [s.name for s in plan.servers] == ["he2", "ru1", "he3", "main"], "abroad and idle, the others, who carries, main"
    assert [s.name for s in plan.due] == ["he2", "he3", "main"], "ru1 has the release"
    text = plan_text(plan)
    assert t("fleet_plan_ahead", count=4, tag="v3.7.0") in text and "v3.6.0 → v3.7.0+4" in text
    assert t("fleet_plan_note") in text


# A duration, or a word that promises one.
DURATION = re.compile(r"\d\s*(?:мин|ч\b|min|h\b|hour)|минут|\bчас|около|долго|быстро|minute|hour|\babout\b|\blong\b|quick", re.IGNORECASE)


@pytest.mark.parametrize("lang", ["ru", "en"])
async def test_the_plan_of_an_update_promises_no_time(world: World, lang: str) -> None:
    """It takes a minute when CI has spoken for the version and an hour when the server runs the tests itself."""
    plan = await world.fleet.plan(ADMIN)
    with use_locale(lang):
        texts = [plan_text(plan), plan_text(plan, needs_code=True), t("relay_update_plan_note")]
        assert DURATION.search(t("fleet_minutes", m=1)) and DURATION.search(t("fleet_hours", h=1, m=30)), "the pattern sees a duration"
    assert len(plan.due) == 4 and [found for text in texts if (found := DURATION.search(text))] == []


async def test_main_on_the_head_of_its_branch_is_left_out(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fleet_module, "checkout_of", lambda _root: ("o", "r", "c" * 40))
    world.ahead["c" * 40] = 0
    plan = await world.fleet.plan(ADMIN, {0})
    assert not plan.due and t("fleet_err_nothing", tag="v3.7.0") in plan_text(plan)
    world.ahead["c" * 40], world.now = 2, world.now + 3600
    assert (await world.fleet.plan(ADMIN, {0})).due


async def test_no_plan_without_github_and_only_for_a_superadmin(world: World) -> None:
    with pytest.raises(AccessDenied):
        await world.fleet.plan(MODERATOR)
    world.github = 503
    with pytest.raises(FleetError) as caught:
        await world.fleet.plan(ADMIN)
    assert caught.value.key == "fleet_err_github"


async def test_an_unknown_distance_is_said_and_stops_nothing(world: World) -> None:
    world.ahead = {}
    plan = await world.fleet.plan(ADMIN)
    assert plan.after_tag is None and t("fleet_plan_ahead_unknown", tag="v3.7.0") in plan_text(plan)


# ── the run ───────────────────────────────────────────────────────────────────


async def test_every_server_one_after_another_main_last(world: World) -> None:
    await world.start()
    assert world.updated == [HE2, RU1, HE3]
    assert world.states() == {"he2": "ok", "ru1": "ok", "he3": "ok", "main": "run"}
    assert any("120/800 — тесты" in text for text in world.shown), "the step of the server is in the one message"
    assert await world.fleet.busy() and await world.fleet.owns(100)
    await world.main_ends()
    assert world.run.state == "done" and set(world.states().values()) == {"ok"}
    assert t("fleet_run_done") in world.shown[-1] and not await world.fleet.busy()
    assert [r["action"] for r in world.audit.rows] == ["fleet_update_started", "fleet_update_finished"]


async def test_a_release_that_came_out_meanwhile_is_not_what_was_confirmed(world: World) -> None:
    world.github = [release("v3.8.0"), release("v3.7.0")]
    world.ahead["v3.8.0"] = 0
    with pytest.raises(FleetError) as caught:
        await world.start()
    assert caught.value.key == "fleet_err_changed" and META_RUN not in world.store.meta


@pytest.mark.parametrize("what", ["head", "tag"])
async def test_code_that_changed_while_the_plan_was_read_is_not_confirmed(world: World, what: str) -> None:
    code = (await world.fleet.plan(ADMIN)).code
    data = go_data("v9999.9999.9999", {RU1}, code)
    assert len(data) == 64 and re.fullmatch(admin_fleet.GO, data)
    # Whoever may push can make two objects that begin alike: every character counts.
    setattr(world, what, getattr(world, what)[:39] + "b")
    with pytest.raises(FleetError) as caught:
        await world.fleet.start(ADMIN, (RU1,), "v3.7.0", AT, choice=choice_of((RU1,)), code=code)
    assert caught.value.key == "fleet_err_moved" and META_RUN not in world.store.meta


@pytest.mark.parametrize("known", ["head", "tag"])
async def test_a_plan_that_knew_one_of_the_commits_holds_that_one(world: World, known: str) -> None:
    other = "tag" if known == "head" else "head"
    kept = getattr(world, other)
    setattr(world, other, None)
    code = (await world.fleet.plan(ADMIN)).code
    setattr(world, other, kept)   # known now: nobody can say that it moved
    mine = getattr(world, known)
    setattr(world, known, "b" * 40)
    with pytest.raises(FleetError) as caught:
        await world.fleet.start(ADMIN, (RU1,), "v3.7.0", AT, choice=choice_of((RU1,)), code=code)
    assert caught.value.key == "fleet_err_moved" and META_RUN not in world.store.meta
    setattr(world, known, mine)
    await world.fleet.start(ADMIN, (RU1,), "v3.7.0", AT, choice=choice_of((RU1,)), code=code)
    await world.settle()
    assert (world.run.head, world.run.tag) == (world.head, world.tag) and world.updated == [RU1]


@pytest.mark.parametrize("what", ["head", "tag"])
async def test_a_commit_of_the_plan_that_github_does_not_confirm_starts_nothing(world: World, what: str) -> None:
    """The run would keep nothing to compare with, and a tag moved an hour later would go unseen."""
    code = (await world.fleet.plan(ADMIN)).code
    setattr(world, what, None)
    with pytest.raises(FleetError) as caught:
        await world.fleet.start(ADMIN, (RU1,), "v3.7.0", AT, choice=choice_of((RU1,)), code=code)
    assert caught.value.key == "fleet_err_unsure" and META_RUN not in world.store.meta and world.updated == []


async def test_a_tag_that_is_gone_is_not_the_one_that_was_confirmed(world: World) -> None:
    code = (await world.fleet.plan(ADMIN)).code
    world.tag = GONE
    for shown in (code, (await world.fleet.plan(ADMIN)).code):
        with pytest.raises(FleetError) as caught:
            await world.fleet.start(ADMIN, (RU1,), "v3.7.0", AT, choice=choice_of((RU1,)), code=shown)
        assert caught.value.key == "fleet_err_moved" and META_RUN not in world.store.meta


async def test_a_tag_deleted_during_the_run_stops_it_even_when_the_releases_are_silent(world: World) -> None:
    update = world.fleet.update_relay
    assert update is not None

    async def and_no_tag(actor: int, relay_id: int, tell: Any) -> RelayEnd:
        world.tag, world.github = GONE, []
        return await update(actor, relay_id, tell)

    world.fleet.update_relay = and_no_tag
    await world.start((HE2, RU1))
    assert world.updated == [HE2] and world.states() == {"he2": "ok", "ru1": "fail"}
    assert t("fleet_fail_tag", name="ru1", tag="v3.7.0") in world.shown[-1]


@pytest.mark.parametrize("extra", ["v3.7.1", "v3.7.0.1", "v99.0", "v03.7.0"])
async def test_a_tag_without_a_release_that_a_relay_would_take_starts_nothing(world: World, extra: str) -> None:
    """A relay reads the tags, not the releases: it would run the deploy.sh of that one as root."""
    code = (await world.fleet.plan(ADMIN)).code
    world.more_tags[extra] = "b" * 40
    for ask in (world.fleet.start(ADMIN, (RU1,), "v3.7.0", AT, choice=choice_of((RU1,)), code=code), world.fleet.plan(ADMIN, {RU1, 0})):
        with pytest.raises(FleetError) as caught:
            await ask
        assert caught.value.key == "fleet_err_tag" and caught.value.params == {"tag": extra, "release": "v3.7.0"}
    assert META_RUN not in world.store.meta
    await world.start({0})   # main does not go by the tags
    await world.main_ends()
    assert world.run.state == "done"


@pytest.mark.parametrize("releases_known", [True, False], ids=["the_releases_answer", "the_releases_are_silent"])
async def test_a_tag_without_a_release_that_comes_during_the_run_stops_it(world: World, releases_known: bool) -> None:
    update = world.fleet.update_relay
    assert update is not None

    async def and_a_tag(actor: int, relay_id: int, tell: Any) -> RelayEnd:
        world.more_tags["v3.7.1"] = "b" * 40
        if not releases_known:
            world.more_tags["v3.7.0"], world.github = "e" * 40, []
        return await update(actor, relay_id, tell)

    world.fleet.update_relay = and_a_tag
    await world.start()
    assert world.updated == [HE2] and world.wizard.runs == {}
    assert world.states() == {"he2": "ok", "ru1": "fail", "he3": "wait", "main": "wait"}
    assert t("fleet_fail_newtag", name="ru1", tag="v3.7.0") in world.shown[-1]
    assert _callbacks(run_keyboard(world.run)) == [f"flt:end:{world.run.id}"], "nothing to repeat: that tag was not confirmed"


async def test_a_list_of_tags_that_cannot_be_read_confirms_nothing(world: World) -> None:
    """Whoever may push could make it too long to read."""
    update = world.fleet.update_relay
    assert update is not None

    async def and_nonsense(actor: int, relay_id: int, tell: Any) -> RelayEnd:
        world.unreadable = {"message": "too many"}
        return await update(actor, relay_id, tell)

    world.fleet.update_relay = and_nonsense
    await world.start((HE2, RU1))
    assert world.updated == [HE2] and t("fleet_fail_tag", name="ru1", tag="v3.7.0") in world.shown[-1]


@pytest.mark.parametrize("what, words", [("head", "fleet_fail_branch"), ("tag", "fleet_fail_tag")], ids=["main", "the_tag"])
@pytest.mark.parametrize("at_main", [False, True], ids=["before_a_relay", "before_main"])
async def test_code_that_changes_during_the_run_stops_it(world: World, at_main: bool, what: str, words: str) -> None:
    """Every server runs it as root, main's redeploy.sh and the tag's deploy.sh: only the confirmed one was seen."""
    world.gate = asyncio.Event()
    await world.start((HE2, 0) if at_main else (HE2, RU1, 0))
    await world.reached(HE2)
    setattr(world, what, "b" * 40)
    world.gate.set()
    world.gate = None
    await world.settle()
    left = "main" if at_main else "ru1"
    shown_as = t("fleet_main_name") if at_main else "ru1"
    assert world.updated == [HE2] and world.wizard.runs == {}
    rest = {} if at_main else {"main": "wait"}
    assert world.run.state == "stopped" and world.states() == {"he2": "ok", left: "fail", **rest}
    assert t(words, name=shown_as, tag="v3.7.0") in world.shown[-1]
    assert [b.callback_data for row in run_keyboard(world.run).inline_keyboard for b in row] == [f"flt:end:{world.run.id}"]


async def test_a_commit_of_main_that_is_not_known_stops_nothing(world: World) -> None:
    world.head = world.tag = None
    await world.start()
    assert (world.run.head, world.run.tag) == ("", "") and world.updated == [HE2, RU1, HE3]
    await world.main_ends()
    assert world.run.state == "done"


async def test_a_release_newer_than_the_one_kept_since_the_plan_is_seen_at_the_start(world: World) -> None:
    """The plan read GitHub a minute ago; a relay takes the newest tag there is by itself."""
    assert (await world.fleet.plan(ADMIN)).target == "v3.7.0"
    world.github, world.ahead["v3.8.0"] = [release("v3.8.0"), release("v3.7.0")], 0
    with pytest.raises(FleetError) as caught:
        await world.start()
    assert caught.value.key == "fleet_err_changed" and world.updated == []


async def test_main_that_moved_since_the_last_plan_is_not_taken_for_up_to_date(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The comparison is kept for a while too, not only the release and the commit."""
    monkeypatch.setattr(fleet_module, "checkout_of", lambda _root: ("o", "r", "c" * 40))
    world.ahead["c" * 40] = 0
    assert [s.name for s in (await world.fleet.plan(ADMIN)).servers if s.state == "noop"] == ["main"]
    world.ahead["c" * 40], world.head = 3, "b" * 40
    await world.start()
    assert world.run.head == "b" * 40 and world.states() == {"he2": "ok", "ru1": "ok", "he3": "ok", "main": "run"}


async def test_a_release_that_comes_out_during_the_run_stops_it_before_the_next_relay(world: World) -> None:
    update = world.fleet.update_relay
    assert update is not None

    async def and_a_release(actor: int, relay_id: int, tell: Any) -> RelayEnd:
        world.github = [release("v3.8.0"), release("v3.7.0")]
        return await update(actor, relay_id, tell)

    world.fleet.update_relay = and_a_release
    await world.start()
    assert world.updated == [HE2] and world.wizard.runs == {}
    assert world.states() == {"he2": "ok", "ru1": "fail", "he3": "wait", "main": "wait"}
    assert t("fleet_fail_release", name="ru1", tag="v3.7.0") in world.shown[-1]
    assert _callbacks(run_keyboard(world.run)) == [f"flt:end:{world.run.id}"], "nothing to repeat: another version was not confirmed"


async def test_github_that_falls_silent_during_the_run_stops_nothing(world: World) -> None:
    update = world.fleet.update_relay
    assert update is not None

    async def and_silence(actor: int, relay_id: int, tell: Any) -> RelayEnd:
        world.github = 503
        return await update(actor, relay_id, tell)

    world.fleet.update_relay = and_silence
    await world.start({HE2, HE3})
    assert world.updated == [HE2, HE3] and world.run.state == "done"


async def test_a_restart_in_the_middle_of_a_relay_goes_on_with_it(world: World) -> None:
    world.gate = asyncio.Event()
    await world.start()
    await world.reached(HE2)
    await world.stop()
    assert world.states()["he2"] == "run" and world.run.state == "running"
    world.gate = None
    await world.boot().resume()
    await world.settle()
    assert world.updated == [HE2, HE2, RU1, HE3], "the same relay is followed on, the finished ones are not touched"
    assert world.states()["main"] == "run"


@pytest.mark.parametrize("began", [pytest.param(True, id="the_update_runs"), pytest.param(False, id="it_did_not_begin")])
async def test_code_that_changes_while_the_bot_is_down_stops_an_update_that_did_not_begin(world: World, began: bool) -> None:
    """Marked as running before the bot stopped, the relay would start code nobody confirmed."""
    world.gate = asyncio.Event()
    await world.start((HE2, RU1))
    await world.reached(HE2)
    if began:
        assert admin_relays.DEPLOY_OP_KIND == fleet_module.RELAY_UPDATE
        await world.tracked.put(TrackedOp(kind=fleet_module.RELAY_UPDATE, target=str(HE2), started_at=1_800_000_000, initiator=ADMIN,
                                          data={"fleet": True}))
    await world.stop()
    world.gate, world.head = None, "b" * 40
    await world.boot().resume()
    await world.settle()
    if began:
        assert world.updated == [HE2, HE2] and world.states() == {"he2": "ok", "ru1": "fail"}
    else:
        assert world.updated == [HE2] and world.states() == {"he2": "fail", "ru1": "wait"}
    assert world.run.state == "stopped"


async def test_the_restart_of_mains_own_update_does_not_lose_the_run(world: World) -> None:
    await world.start({0})
    await world.stop()
    world.boot()
    await world.main_ends()   # the wizard's report comes from the bot started anew
    assert world.run.state == "done" and world.states() == {"main": "ok"}


def _of_v3_10_0(**main: Any) -> str:
    """``fleet_run`` as v3.10.0 writes it in main's own step: every server has the estimate of that version."""
    rows = ((HE2, "he2", "ok"), (RU1, "ru1", "ok"), (HE3, "he3", "ok"), (0, "main", "run"))
    return json.dumps({
        "actor": ADMIN, "chat_id": ADMIN, "head": "a" * 40, "id": 1_800_000_000, "message_id": 10, "state": "running", "stop_after": False,
        "tag": "e" * 40, "target": "v3.7.0", "servers": [{
            "detail": "", "finished": 1_800_000_060 if state == "ok" else None, "id": i, "minutes": 90, "name": name, "now": "v3.6.0",
            "passed": True if i else None, "started": 1_800_000_000, "state": state, "then": "v3.7.0", "why": "",
            "wizard_run": None if i else 100, **({} if i else main)} for i, name, state in rows]})


async def test_the_new_version_goes_on_with_the_run_that_v3_10_0_began(world: World) -> None:
    """The main server is updated last, in the middle of the run: its new code reads what the old one wrote."""
    await world.start({0})   # the wizard's run 100
    await world.stop()
    world.store.meta[META_RUN] = _of_v3_10_0()
    world.boot()
    assert await world.fleet.busy() and await world.fleet.owns(100)
    await world.main_ends()
    assert world.run.state == "done" and world.states() == {"he2": "ok", "ru1": "ok", "he3": "ok", "main": "ok"}
    assert t("fleet_run_done") in world.shown[-1] and f"he2: v3.7.0 — {t('fleet_minutes', m=1)}" in world.shown[-1]
    assert "minutes" not in world.store.meta[META_RUN] and world.updated == []


async def test_a_run_of_v3_10_0_that_stopped_is_repeated_by_the_new_version(world: World) -> None:
    stopped = json.loads(_of_v3_10_0(state="fail", why="update", wizard_run=None))
    world.store.meta[META_RUN] = json.dumps(stopped | {"state": "stopped"})
    await world.boot().go_on(ADMIN, 1_800_000_000, AT)
    await world.settle()
    await world.main_ends()
    assert world.run.state == "done" and world.states()["main"] == "ok"


@pytest.mark.parametrize("servers", [[1], [None], [{"id": 1}], [{"id": 1, "name": "x", "now": "", "then": "", "new": 1}], None],
                         ids=["a_number", "nothing", "too_little", "unknown", "no_list"])
def test_a_damaged_run_is_no_run(servers: Any) -> None:
    assert FleetRun.parse(json.dumps(json.loads(_of_v3_10_0()) | {"servers": servers})) is None


async def test_a_finished_server_shows_how_long_it_took(world: World) -> None:
    world.lasts = {HE2: 65, HE3: 5400}
    await world.start({HE2, HE3})
    assert f"✅ he2: v3.7.0 — {t('fleet_minutes', m=1)}" in world.shown[-1]
    assert f"✅ he3: v3.7.0 — {t('fleet_hours', h=1, m=30)}" in world.shown[-1]


async def test_a_run_of_main_reported_before_the_run_here_went_on_is_not_lost(world: World) -> None:
    await world.start({0})
    await world.stop()
    world.wizard.over(100)
    await world.boot().resume()
    await world.settle()
    assert world.run.state == "done"


async def test_a_wizard_run_whose_number_was_not_kept_is_not_started_twice(world: World) -> None:
    await world.start({0})
    data = json.loads(world.store.meta[META_RUN])
    data["servers"][0]["wizard_run"] = None
    world.store.meta[META_RUN] = json.dumps(data)
    await world.boot().resume()
    await world.settle()
    assert list(world.wizard.runs) == [100] and world.run.servers[0].wizard_run == 100


async def test_the_second_relay_fails_and_nothing_else_is_touched(world: World) -> None:
    world.ends[RU1] = RelayEnd("failed", detail="❌ тесты не прошли")
    await world.start()
    assert world.updated == [HE2, RU1] and world.wizard.runs == {}
    assert world.states() == {"he2": "ok", "ru1": "fail", "he3": "wait", "main": "wait"}
    assert t("fleet_fail_relay", name="ru1") in world.shown[-1] and "тесты не прошли" in world.shown[-1]
    assert not await world.fleet.busy(), "the owner may do something else with the servers meanwhile"
    run = world.run
    assert _callbacks(run_keyboard(run)) == [f"flt:rty:{run.id}", f"flt:skp:{run.id}", f"admin:relay:{RU1}:ag:log", f"flt:end:{run.id}"]
    del world.ends[RU1]
    await world.fleet.go_on(ADMIN, run.id, AT)
    await world.settle()
    assert world.updated == [HE2, RU1, RU1, HE3] and world.states()["ru1"] == "ok"


async def test_a_failed_relay_is_left_out_or_the_run_ends(world: World) -> None:
    world.ends = {HE2: RelayEnd("failed"), HE3: RelayEnd("failed")}
    await world.start({HE2, HE3})
    await world.fleet.go_on(ADMIN, world.run.id, AT, skip=True)
    await world.settle()
    assert world.states() == {"he2": "skip", "he3": "fail"}
    await world.fleet.end(ADMIN, world.run.id, AT)
    assert world.run.state == "ended" and t("fleet_run_ended") in world.shown[-1]
    with pytest.raises(FleetError) as caught:
        await world.fleet.go_on(ADMIN, world.run.id, AT)
    assert caught.value.key == "fleet_err_over"


@pytest.mark.parametrize("answers, state", [
    ([True, False, False, True], "ok"), ([True, False], "fail"), ([False], "ok"), ([None], "ok"), ([True, None], "ok"),
], ids=["comes_back", "gone", "did_not_pass_before", "never_known", "not_known_now"])
async def test_the_traffic_through_a_relay_after_its_update(world: World, answers: list[bool | None], state: str) -> None:
    world.relays.traffic[HE2] = answers
    await world.start({HE2})
    assert world.states() == {"he2": state}
    if state == "fail":
        assert t("fleet_fail_traffic", name="he2") in world.shown[-1] and len(world.timer.waits) == 5


@pytest.mark.parametrize("end, words", [
    (RelayEnd("busy"), "fleet_fail_busy"), (None, "fleet_fail_gone"),
], ids=["busy", "unreachable"])
async def test_a_relay_that_did_not_start(world: World, end: RelayEnd | None, words: str) -> None:
    async def gone(*_: Any) -> RelayEnd:
        if end is None:
            raise ServiceError("timed out", key="relay_ssh_timeout")
        return end

    world.fleet.update_relay = gone
    await world.start({HE2, HE3})
    assert world.states() == {"he2": "fail", "he3": "wait"} and t(words, name="he2") in world.shown[-1]


async def test_a_relay_that_has_the_release_already_is_not_a_failure(world: World) -> None:
    world.ends[HE2] = RelayEnd("noop", "v3.7.0")
    await world.start({HE2})
    assert world.run.state == "done" and world.states() == {"he2": "noop"} and t("fleet_line_there") in world.shown[-1]


@pytest.mark.parametrize("end", [RelayEnd("ok", "v3.6.0"), RelayEnd("noop")], ids=["rolled_back", "nothing_to_roll_back_to"])
async def test_a_rollback_that_ran_there_already_is_not_taken_for_the_update(world: World, end: RelayEnd) -> None:
    """The relay's running deploy is followed on, not started over: what it leaves is another version."""
    world.ends[HE2] = end
    await world.start({HE2, HE3})
    assert world.states() == {"he2": "fail", "he3": "wait"}
    assert t("fleet_fail_other", name="he2", now="v3.6.0", tag="v3.7.0") in world.shown[-1]
    del world.ends[HE2]
    await world.fleet.go_on(ADMIN, world.run.id, AT)
    await world.settle()
    assert world.states() == {"he2": "ok", "he3": "ok"}


async def test_a_relay_tried_again_still_owes_the_traffic_it_had(world: World) -> None:
    world.relays.traffic[HE2] = [True, False]
    await world.start({HE2})
    assert world.states() == {"he2": "fail"}
    world.ends[HE2] = RelayEnd("noop", "v3.7.0")
    await world.fleet.go_on(ADMIN, world.run.id, AT)
    await world.settle()
    assert world.states() == {"he2": "fail"} and t("fleet_fail_traffic", name="he2") in world.shown[-1]
    world.relays.traffic[HE2] = [True]
    await world.fleet.go_on(ADMIN, world.run.id, AT)
    await world.settle()
    assert world.states() == {"he2": "noop"}


async def test_an_update_that_breaks_off_does_not_leave_the_run_hanging(world: World) -> None:
    async def broken(*_: Any) -> RelayEnd:
        raise KeyError("x")

    world.fleet.update_relay = broken
    await world.start({HE2, HE3})
    assert world.run.state == "stopped" and world.states() == {"he2": "fail", "he3": "wait"}


async def test_stop_after_the_current_one(world: World) -> None:
    world.gate = asyncio.Event()
    await world.start({HE2, HE3})
    await world.reached(HE2)
    await world.fleet.stop_after(ADMIN, world.run.id, True, AT)
    assert t("fleet_run_stops") in world.shown[-1]
    world.gate.set()
    world.gate = None
    await world.settle()
    assert world.run.state == "paused" and world.states() == {"he2": "ok", "he3": "wait"}
    assert _callbacks(run_keyboard(world.run)) == [f"flt:rty:{world.run.id}", f"flt:end:{world.run.id}"]
    await world.fleet.go_on(ADMIN, world.run.id, AT)
    await world.settle()
    assert world.run.state == "done"


async def test_a_confirmation_holds_for_a_day(world: World) -> None:
    world.ends[HE2] = RelayEnd("failed")
    await world.start({HE2})
    world.now += DAY + 1
    with pytest.raises(FleetError) as caught:
        await world.fleet.go_on(ADMIN, world.run.id, AT)
    assert caught.value.key == "fleet_err_old" and world.run.state == "ended" and world.updated == [HE2]


async def test_mains_update_stopped_by_a_check_and_finished_from_its_own_message(world: World) -> None:
    await world.start({0})
    await world.main_ends("failed")
    assert world.states() == {"main": "fail"} and t("fleet_fail_main", name=t("fleet_main_name")) in world.shown[-1]
    # «Оставить как есть и обновить» of the wizard's own message (docs/deployment.md): another run.
    await world.fleet.wizard_finished(world.wizard.over(150, "failed"))
    await world.fleet.wizard_finished(world.wizard.over(151, mode="dump"))
    assert world.run.state == "stopped"
    await world.fleet.wizard_finished(world.wizard.over(152))
    await world.settle()
    assert world.run.state == "done"


async def test_main_waits_for_a_busy_wizard_and_gives_up_in_the_end(world: World) -> None:
    await world.start({HE2})
    world.wizard.runs[7] = wizard_run(id=7, mode="selfcheck", started_by=None)
    run = FleetRun(5, ADMIN, *AT, "v3.7.0", [fleet_module.Server(0, "main", "v3.6.0", "v3.7.0")])
    world.store.meta[META_RUN] = run.dump()
    await world.boot().resume()
    await world.settle()
    assert world.states() == {"main": "fail"} and sum(world.timer.waits) == fleet_module.WIZARD_WAIT
    assert t("fleet_fail_busy", name=t("fleet_main_name")) in world.shown[-1]


async def test_code_that_changes_while_main_waits_for_the_wizard_is_not_installed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.wizard.runs[7] = wizard_run(id=7, mode="selfcheck", started_by=None)
    run = FleetRun(5, ADMIN, *AT, "v3.7.0", [fleet_module.Server(0, "main", "v3.6.0", "v3.7.0")], head="a" * 40)
    world.store.meta[META_RUN] = run.dump()
    world.boot()

    async def wait(_event: asyncio.Event, _timeout: float) -> bool:
        world.head = "b" * 40
        world.wizard.over(7, mode="selfcheck")
        return False

    monkeypatch.setattr(world.timer, "wait", wait)
    await world.fleet.resume()
    await world.settle()
    assert world.states() == {"main": "fail"} and list(world.wizard.runs) == [7]
    assert t("fleet_fail_branch", name=t("fleet_main_name")) in world.shown[-1]


# ── what excludes what ────────────────────────────────────────────────────────


async def test_a_run_does_not_go_on_while_os_packages_are_installed(world: World) -> None:
    services = _ui(world)
    world.ends[HE2] = RelayEnd("failed")
    await world.start({HE2, HE3})
    world.packages_run = True
    retry = FakeCallback(f"flt:rty:{world.run.id}")
    await admin_fleet.fleet_run_button(retry, services)  # type: ignore[arg-type]
    await world.settle()
    assert world.run.state == "stopped" and world.updated == [HE2] and retry.message.edits == []
    assert retry.alerts == [(t("fleet_err_packages"), True)]
    world.packages_run, world.wizard.runs[7] = False, wizard_run(id=7, mode="packages")   # main's own packages
    await admin_fleet.fleet_run_button(retry, services)  # type: ignore[arg-type]
    await world.settle()
    assert world.run.state == "stopped" and world.updated == [HE2] and len(retry.alerts) == 2
    world.wizard.over(7, mode="packages")
    del world.ends[HE2]
    await admin_fleet.fleet_run_button(retry, services)  # type: ignore[arg-type]
    await world.settle()
    assert world.run.state == "done"


async def test_what_a_good_update_warns_of_is_in_the_report(world: World) -> None:
    world.ends |= {HE2: RelayEnd("ok", "v3.7.0", "⚠️ нет личного ключа"), HE3: RelayEnd("ok", "v3.7.0", "⚠️" + "x" * 1500)}
    await world.start({HE2, HE3})
    assert world.run.state == "done"
    text = world.shown[-1]
    assert "<b>he2</b>\n⚠️ нет личного ключа" in text and f"<b>he3</b>\n{t('fleet_warnings_more')}" in text


async def test_a_second_run_and_other_work_are_refused(world: World) -> None:
    world.packages_run = True
    with pytest.raises(FleetError) as caught:
        await world.start()
    assert caught.value.key == "fleet_err_packages"
    world.packages_run, world.wizard.runs[7] = False, wizard_run(id=7)
    with pytest.raises(FleetError) as caught:
        await world.start()
    assert caught.value.key == "wizard_busy"
    del world.wizard.runs[7]
    world.gate = asyncio.Event()
    await world.start()
    with pytest.raises(FleetError) as caught:
        await world.start()
    assert caught.value.key == "fleet_err_open"
    await world.reached(HE2)
    await world.stop()


async def test_no_os_packages_while_servers_are_updated(world: World) -> None:
    packages = PackagesService(store=world.store, users=Users(), audit=world.audit, wizard=None, relays=world.relays,  # type: ignore[arg-type]
                               tracked=TrackedOps(world.store))  # type: ignore[arg-type]
    packages.wizard = world.wizard  # type: ignore[assignment]
    packages.held = world.fleet.busy
    world.gate = asyncio.Event()
    await world.start()
    for refused in (packages.start_main(ADMIN, "security"), packages.start_relays(ADMIN, [HE2], "security"),
                    packages.enqueue(ADMIN, [HE2], "security")):
        with pytest.raises(InvalidOperation) as caught:
            await refused
        assert caught.value.key == "packages_err_fleet"
    assert await packages.maybe_auto_main() is None
    await world.reached(HE2)
    await world.stop()


async def test_of_two_starts_at_once_one_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The plan is read anew for some seconds, and so is what the packages need: neither slips in."""
    packages = PackagesService(store=world.store, users=Users(), audit=world.audit, wizard=None, relays=world.relays,  # type: ignore[arg-type]
                               tracked=TrackedOps(world.store))  # type: ignore[arg-type]
    started: list[str] = []

    async def begin(_actor: int, mode: str, *_: Any, **__: Any) -> Any:
        started.append(mode)
        world.wizard.runs[7] = wizard_run(id=7, mode=mode)
        return world.wizard.runs[7]

    packages.wizard = SimpleNamespace(start=begin)  # type: ignore[assignment]
    packages.held, world.fleet.packages = world.fleet.busy, packages
    refused: list[str | None] = []
    plan, word = world.fleet.plan, packages._word

    async def beside_the_packages() -> str:
        with pytest.raises(FleetError) as caught:
            await world.start()
        refused.append(caught.value.key)
        return await word()

    async def beside_the_plan(*args: Any, **kw: Any) -> Any:
        for start in (packages.start_main(ADMIN, "security"), packages.start_relays(ADMIN, [HE2], "security")):
            with pytest.raises(InvalidOperation) as caught:
                await start
            refused.append(caught.value.key)
        return await plan(*args, **kw)

    monkeypatch.setattr(packages, "_word", beside_the_packages)
    await packages.start_main(ADMIN, "security")
    assert refused == ["fleet_err_packages"] and started == ["packages"] and world.updated == []
    with pytest.raises(FleetError) as caught:
        await world.start()
    assert caught.value.key == "wizard_busy", "begun: the wizard's run says it from here on"
    world.wizard.over(7, mode="packages")
    monkeypatch.setattr(world.fleet, "plan", beside_the_plan)
    await world.start({HE2})
    assert refused[1:] == ["packages_err_fleet"] * 2 and started == ["packages"] and world.updated == [HE2]
    assert not await packages.busy() and not await world.fleet.busy()


# ── a new release ─────────────────────────────────────────────────────────────


async def test_a_release_is_told_once(world: World) -> None:
    await world.fleet.tick()
    assert world.told == [("v3.7.0", ["he2", "ru1", "he3", "main"])]
    asked = len(world.asked)
    await world.fleet.tick()
    assert len(world.asked) == asked, "GitHub is asked once in six hours"
    world.now += 6 * 3600
    await world.fleet.tick()
    await world.boot().tick()
    assert len(world.told) == 1 and len(world.asked) > asked, "the same version is not told again, not after a restart either"
    world.now += 6 * 3600
    world.github = [release("v3.8.0-rc1", prerelease=True), release("v3.9.0", draft=True), release("v3.7.1"), release("v3.7.0")]
    await world.fleet.tick()
    assert [tag for tag, _ in world.told] == ["v3.7.0", "v3.7.1"], "drafts and prereleases are left out"


async def test_github_down_is_silent_and_an_undelivered_notice_comes_later(world: World) -> None:
    world.github = 502
    await world.fleet.tick()
    assert world.told == []

    async def nobody(*_: Any) -> None:
        raise RuntimeError("Telegram is away")

    world.github, world.now, world.fleet.notify = [release("v3.7.0")], world.now + 6 * 3600, nobody
    await world.fleet.tick()
    world.fleet.notify = world.notify
    await world.fleet.tick()
    assert len(world.told) == 1


async def test_no_notice_when_all_have_it_or_it_is_off(world: World) -> None:
    await world.fleet.set_notices(ADMIN, False)
    await world.fleet.tick()
    assert world.asked == [] and world.told == []
    await world.fleet.set_notices(ADMIN, True)
    world.relays.versions = dict.fromkeys(world.relays.versions, "v3.7.0")
    (world.root / "pyproject.toml").write_text('[project]\nversion = "3.7.0"\n', encoding="utf-8")
    await world.fleet.tick()
    assert world.told == [] and json.loads(world.store.meta[META_NOTICE])["told"] == "v3.7.0"


def test_the_versions() -> None:
    assert version_of("v3.7.0") == version_of("v3.7.0-12-gabcdef0") == (3, 7, 0)
    assert version_of("v3.7.0.1") is None and version_of("#21") is None
    with pytest.raises(GithubError):
        newest({"message": "Not Found"})
    assert newest([release("v3.9.0"), release("v3.10.0"), release("nightly")]).tag == "v3.10.0"  # type: ignore[union-attr]
    assert newest([]) is None


def test_the_notice_is_short_and_russian() -> None:
    assert INSTALL_HEADING in (ROOT / "scripts/release.py").read_text(encoding="utf-8")
    body = (ROOT / "docs/releases/v3.7.0.md").read_text(encoding="utf-8") + f"\n{INSTALL_HEADING}\n\n```bash\ncurl x\n```\n"
    found = newest([release("v3.7.0", body=body)])
    assert found is not None and "curl" not in found.body
    notes = release_notes(found.body)
    assert len(notes) <= 1600 and notes.endswith("…") and "3.7.0 — 2026" not in notes
    assert "**" not in notes and "`" not in notes and notes.startswith("Минорный релиз")
    assert release_notes("## 1\n\nКоротко <b>\n\n### Исправлено\n* **Раз** [два](http://x)") == "Коротко &lt;b&gt;\n\n<b>Исправлено</b>\n• Раз два"
    behind = [fleet_module.Server(2, "he2", "v3.6.0", ""), fleet_module.Server(0, "main", "v3.6.0", "")]
    text, markup = notice_text(found, behind), notice_keyboard(found, behind)
    assert "he2 (v3.6.0)" in text and len(text) < 4096
    assert [b.callback_data or b.url for row in markup.inline_keyboard for b in row] == ["flt:all", "flt:pick", found.url, "notice:ok"]


# ── the screens ───────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_fleet, "ensure_private_callback", yes)


def _ui(world: World) -> Any:
    return SimpleNamespace(fleet=world.fleet, users=Users(), totp=None)


async def test_from_the_menu_to_the_run(world: World) -> None:
    services = _ui(world)
    menu = FakeCallback("flt:menu")
    await admin_fleet.fleet_menu(menu, _fsm(), services)  # type: ignore[arg-type]
    text, markup = menu.message.edits[-1]
    assert "🟡 he2: v3.6.0" in text and t("fleet_latest", tag="v3.7.0", date="2026-12-25") in text
    assert _callbacks(markup) == ["flt:all", "flt:pick", "flt:ntf:0", "wiz:menu"]
    for data in ("flt:pick", f"flt:one:{HE2}", f"flt:one:{RU1}", f"flt:one:{RU1}"):
        pick = FakeCallback(data)
        await admin_fleet.fleet_pick(pick, services)  # type: ignore[arg-type]
    assert world.fleet.picked(ADMIN) == {HE2} and "flt:plan" in _callbacks(pick.message.edits[-1][1])
    plan = FakeCallback("flt:plan")
    await admin_fleet.fleet_plan(plan, _fsm(), services)  # type: ignore[arg-type]
    assert _callbacks(plan.message.edits[-1][1]) == [go_data("v3.7.0", {HE2}, code_of("a" * 40, "e" * 40)), "flt:menu"]
    await admin_fleet.fleet_go(FakeCallback(go_data("v3.7.0", {HE2}, code_of("a" * 40, "e" * 40))), _fsm(), services)  # type: ignore[arg-type]
    await world.settle()
    assert world.updated == [HE2] and world.run.state == "done"


async def test_a_plan_confirms_the_servers_it_showed(world: World) -> None:
    """The choice was changed in another message after this plan."""
    services = _ui(world)
    world.fleet.pick(ADMIN, {HE2})
    plan = FakeCallback("flt:plan")
    await admin_fleet.fleet_plan(plan, _fsm(), services)  # type: ignore[arg-type]
    data = _callbacks(plan.message.edits[-1][1])[0]
    world.fleet.pick(ADMIN, {HE2, HE3, 0})
    press = FakeCallback(data)
    await admin_fleet.fleet_go(press, _fsm(), services)  # type: ignore[arg-type]
    assert press.alerts == [(t("fleet_err_choice"), True)]
    with pytest.raises(FleetError) as caught:   # a code entered on the plan
        await world.fleet.start(ADMIN, world.fleet.picked(ADMIN), "v3.7.0", AT, choice=data.rsplit(":", 1)[1])
    assert caught.value.key == "fleet_err_choice" and world.updated == [] and len(data.encode()) <= 64


async def test_all_the_servers_are_picked_at_once_and_a_run_that_goes_on_is_shown_instead(world: World) -> None:
    services = _ui(world)
    await admin_fleet.fleet_plan(FakeCallback("flt:all"), _fsm(), services)  # type: ignore[arg-type]
    assert world.fleet.picked(ADMIN) == {RU1, HE2, HE3, 0}
    world.ends[HE2] = RelayEnd("failed")
    await world.start()
    shown = len(world.shown)
    again = FakeCallback("flt:all")
    again.message.message_id = 44
    await admin_fleet.fleet_plan(again, _fsm(), services)  # type: ignore[arg-type]
    assert again.message.edits == [] and len(world.shown) == shown + 1 and world.run.message_id == 44
    end = FakeCallback(f"flt:end:{world.run.id}")
    await admin_fleet.fleet_run_button(end, services)  # type: ignore[arg-type]
    assert world.run.state == "ended"
    await admin_fleet.fleet_run_button(end, services)  # type: ignore[arg-type]
    assert t("fleet_err_over") in end.message.edits[-1][0]


async def test_the_notices_are_switched_beside_the_button(world: World) -> None:
    press = FakeCallback("flt:ntf:0")
    await admin_fleet.fleet_notices(press, _ui(world))  # type: ignore[arg-type]
    assert not await world.fleet.notices_on() and "flt:ntf:1" in _callbacks(press.message.edits[-1][1])


async def test_github_down_still_shows_the_servers(world: World) -> None:
    world.github = 500
    menu, plan = FakeCallback("flt:menu"), FakeCallback("flt:all")
    await admin_fleet.fleet_menu(menu, _fsm(), _ui(world))  # type: ignore[arg-type]
    assert "⚪ he2: v3.6.0" in menu.message.edits[-1][0]
    await admin_fleet.fleet_plan(plan, _fsm(), _ui(world))  # type: ignore[arg-type]
    assert t("fleet_err_github") in plan.message.edits[-1][0]


# ── the one message ───────────────────────────────────────────────────────────


async def test_the_run_moves_in_its_message_and_ends_there(world: World, fake_timer: Any) -> None:
    bot = FakeBot()
    screen = TelegramFleetScreen(bot, world.fleet)  # type: ignore[arg-type]
    run = FleetRun(5, ADMIN, *AT, "v3.7.0", [fleet_module.Server(2, "he2", "v3.6.0", "v3.7.0", state="run")])
    assert await screen.show(run, True) is None
    assert bot.edits[-1][:2] == AT and "🔄 he2: v3.6.0 → v3.7.0" in bot.edits[-1][2]
    await fake_timer.parked(1)
    run.doing = ("тесты", 400, 800)
    await screen.show(run, False)
    await fake_timer.advance(3.0)
    assert "400/800 — тесты" in bot.edits[-1][2] and "50%" in bot.edits[-1][2]
    run.message_id = 11   # opened from the menu again: it goes on there
    await screen.show(run, True)
    assert [m for _, m, _, _ in bot.edits[-2:]] == [10, 11] and bot.edits[-2][2] == t("wizard_progress_moved")
    run.state, run.servers[0].state = "done", "ok"
    await screen.show(run, True)
    assert t("fleet_run_done") in bot.edits[-1][2] and "*" not in bot.edits[-1][2] and bot.sent == []


async def test_the_message_speaks_the_language_of_who_started_it(world: World) -> None:
    async def english(_user: int) -> str:
        return "en"

    await world.start({0})
    world.fleet.language = english
    bot = FakeBot()
    screen = TelegramFleetScreen(bot, world.fleet)  # type: ignore[arg-type]
    await screen.show(world.run, True)
    assert "At the end of this step the bot restarts" in bot.edits[-1][2]


async def test_a_message_that_is_gone_is_sent_anew(world: World) -> None:
    bot = FakeBot(gone=frozenset({10}))
    run = FleetRun(5, ADMIN, *AT, "v3.7.0", [fleet_module.Server(2, "he2", "v3.6.0", "v3.7.0", state=FAIL)], state="stopped")
    world.store.meta[META_RUN] = run.dump()
    world.fleet.screen = TelegramFleetScreen(bot, world.fleet).show  # type: ignore[arg-type]
    await world.fleet.end(ADMIN, 5, AT)
    assert len(bot.sent) == 1 and world.run.message_id == 501


async def test_a_gone_message_that_could_not_be_replaced_at_once_is_replaced_later(world: World, fake_timer: Any) -> None:
    """After the bot's start the message is gone and Telegram does not take a new one yet."""
    bot, send = FakeBot(gone=frozenset({10})), FakeBot.send_message
    run = FleetRun(5, ADMIN, *AT, "v3.7.0", [fleet_module.Server(2, "he2", "v3.6.0", "v3.7.0", state="run")])
    world.store.meta[META_RUN] = run.dump()
    screen = TelegramFleetScreen(bot, world.fleet)  # type: ignore[arg-type]
    world.fleet.screen = screen.show
    await world.fleet.set_notices(ADMIN, False)

    async def away(*_: Any, **__: Any) -> None:
        raise RuntimeError("no network")

    bot.send_message = away  # type: ignore[method-assign]
    assert await world.fleet.watch(ADMIN, AT)
    assert bot.sent == [] and world.run.message_id == 10
    bot.send_message = lambda *a, **kw: send(bot, *a, **kw)  # type: ignore[method-assign]
    await world.fleet.tick()
    assert len(bot.sent) == 1 and world.run.message_id == 501
    await world.fleet.tick()
    assert len(bot.sent) == 1, "shown: nothing is owed any more"
    assert screen._screen._live is not None
    await screen._screen._live[1].end()


async def test_a_message_deleted_during_the_run_is_replaced(world: World, fake_timer: Any) -> None:
    """The run may take hours: without its message there is neither the progress nor «⏸»."""
    bot = FakeBot()
    run = FleetRun(5, ADMIN, *AT, "v3.7.0", [fleet_module.Server(2, "he2", "v3.6.0", "v3.7.0", state="run")])
    world.store.meta[META_RUN] = run.dump()
    screen = TelegramFleetScreen(bot, world.fleet)  # type: ignore[arg-type]
    world.fleet.screen = screen.show
    await world.fleet.set_notices(ADMIN, False)
    assert await world.fleet.watch(ADMIN, AT)
    await fake_timer.parked(1)
    bot.gone = frozenset({10})
    await fake_timer.advance(3.0)   # a frame finds nothing to edit and sends nothing
    assert bot.sent == []
    await world.fleet.progress("тесты", 400, 800)
    assert len(bot.sent) == 1 and world.run.message_id == 501 and "400/800" in bot.sent[0][1]
    await world.fleet.progress("тесты", 500, 800)
    await world.fleet.tick()
    assert len(bot.sent) == 1, "one message, and it moves"
    assert screen._screen._live is not None and not screen._screen._live[1].gone
    await screen._screen._live[1].end()


async def test_a_run_confirmed_while_the_last_ones_report_is_being_sent_does_not_hang(world: World) -> None:
    sending, sent = asyncio.Event(), asyncio.Event()

    async def slow(run: FleetRun, now: bool) -> int | None:
        if run.state == "done" and not sent.is_set():
            sending.set()
            await sent.wait()
        return await world.screen(run, now)

    world.fleet.screen = slow
    await world.fleet.start(ADMIN, {HE2}, "v3.7.0", AT, choice=choice_of({HE2}))
    await sending.wait()
    await world.fleet.start(ADMIN, {RU1}, "v3.7.0", AT, choice=choice_of({RU1}))
    sent.set()
    await world.settle()
    assert world.updated == [HE2, RU1] and world.run.state == "done" and world.states() == {"ru1": "ok"}


async def test_a_result_telegram_did_not_take_is_shown_later(world: World) -> None:
    async def away(*_: Any) -> int | None:
        raise RuntimeError("no network")

    world.fleet.screen = away
    await world.start({HE2})
    world.fleet.screen = world.screen
    await world.fleet.set_notices(ADMIN, False)
    await world.fleet.tick()
    assert t("fleet_run_done") in world.shown[-1]


async def test_mains_run_is_a_step_here_and_not_a_message_of_the_wizard(world: World) -> None:
    await world.start({0})
    bot = FakeBot()
    screen = TelegramFleetScreen(bot, world.fleet)  # type: ignore[arg-type]
    notifier = TelegramWizardNotifier(bot=bot, service=SimpleNamespace(), admin_ids={ADMIN})  # type: ignore[arg-type]
    notifier.elsewhere_moves, notifier.elsewhere_over = screen.wizard_progress, screen.wizard_finished
    run = await world.wizard.active()
    snap = StatusSnapshot(deploy_progress=PROGRESS)
    await notifier.progress(run, snap)
    assert t("deploy_step_tests") in world.shown[-1]
    assert await notifier.finished(world.wizard.over(run.id), snap) and bot.texts() == []
    world.wizard.runs[run.id] = run
    snap.deploy_warnings = [{"code": "x"}]  # type: ignore[list-item]
    assert not await screen.wizard_finished(world.wizard.over(run.id), snap), "a warning is told by the wizard's report"


# ── a relay's update as a step of the run ─────────────────────────────────────


async def _tell(told: list[tuple[Any, ...]], *step: Any) -> None:
    told.append(step)


@pytest.mark.parametrize("last, state", [
    (status("succeeded", message="updated to v9.1.0", release="v9.1.0", warnings=[{"code": "no_personal_key", "text": ""}]), "ok"), (status("failed", message="tests"), "failed"),
], ids=["ok", "failed"])
async def test_a_dropped_session_is_no_failure_and_the_verdict_is_the_deploys(prod: Any, fake_timer: Any, last: Any, state: str) -> None:  # noqa: F811
    await _agent_v(prod, "12")
    services, told = _svc(prod), []  # type: ignore[var-annotated]
    relay = Relay(prod, [status("running", progress=PROGRESS), status("running", progress=PROGRESS), last], ends_with=DROPPED)
    task = asyncio.create_task(admin_relays.update_relay_for_fleet(services, ADMIN, 1, lambda *step: _tell(told, *step)))
    await relay.started.wait()
    stored = await services.tracked_ops.get(admin_relays.DEPLOY_OP_KIND, "1")
    assert stored.data["fleet"] is True and stored.chat_id is None
    relay.cut()
    await fake_timer.drive(task, admin_relays.UPDATE_POLL_SECONDS)
    end = await task
    assert end.state == state and any(step[0] == t("deploy_step_tests") for step in told)
    assert (end.release, end.detail) == ("v9.1.0", "⚠️ " + t("deploy_warn_no_personal_key")) if state == "ok" else end.detail
    assert await services.tracked_ops.get(admin_relays.DEPLOY_OP_KIND, "1") is None


async def test_after_a_restart_the_relay_is_followed_and_not_updated_again(prod: Any, fake_timer: Any) -> None:  # noqa: F811
    await _agent_v(prod, "12")
    services, bot = _svc(prod), FakeBot()
    relay = Relay(prod, [status("succeeded", age=50, message="updated to v9.1.0", unit="inactive")], running=True)
    op = _op()
    op.data["fleet"] = True
    await services.tracked_ops.put(op)
    admin_relays.install_relay_deploy_resumer(bot, services)
    await services.tracked_ops.resume_on_startup()
    await asyncio.sleep(0)
    assert bot.texts() == [], "the run of all servers goes on with it, not the relay's own message"
    end = await admin_relays.update_relay_for_fleet(services, ADMIN, 1, lambda *step: _tell([], *step))
    assert end.state == "ok" and "update" not in relay.requests()


async def test_a_rollback_it_was_attached_to_is_followed_as_one_after_a_restart(prod: Any, fake_timer: Any) -> None:  # noqa: F811
    await _agent_v(prod, "12")
    services = _svc(prod)
    relay = Relay(prod, [status("succeeded", age=50, kind="rollback", message="rolled back to v3.5.0", release="v3.5.0", unit="inactive")],
                  running=True)
    op = _op(command="rollback")
    op.data["fleet"] = True
    await services.tracked_ops.put(op)
    end = await admin_relays.update_relay_for_fleet(services, ADMIN, 1, lambda *step: _tell([], *step))
    assert (end.state, end.release) == ("ok", "v3.5.0") and not {"update", "rollback"} & set(relay.requests())


async def test_a_relay_that_is_updated_from_its_own_page_is_busy(prod: Any) -> None:  # noqa: F811
    number = admin_relays.UPDATE_RUNS.start(1)
    assert number is not None
    try:
        end = await admin_relays.update_relay_for_fleet(_svc(prod), ADMIN, 1, lambda *step: _tell([], *step))
    finally:
        admin_relays.UPDATE_RUNS.finish(1)
    assert end.state == "busy"
