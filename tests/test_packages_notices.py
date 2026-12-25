"""«🔔 Уведомления» of the packages: what the bot tells by itself (services/packages_notices.py).

* the matrix of the kinds and the levels, driven through the service: each kind comes at once, waits for the daily
  message or does not come — and every kind there is has its row;
* the level is apart from the mode and from who installs the security updates; a setting of an
  earlier version (off / notify / confirm / auto_security) reads as «important», installs nothing
  and leaves the owner alone;
* what a level kept quiet is shown: a louder one brings nothing old; the state is on the screen,
  a failure and a skipped reboot with ⚠️;
* one daily message for every server, in the morning of the display zone, once — across a restart;
* a list the bot's (or the admin's) own run left is not news;
* Telegram down: nothing important is lost, nothing is told twice;
* a run an admin started reports at every level;
* THE one way out: nothing in the section sends past the gate, no kind lacks a weight.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_wizard_handlers import Callback, FakeTotp, wizard_run
from test_admin_wizard_handlers import Users as People
from test_packages_service import (
    ADMIN,
    STARTED,
    Timer,
    Users,
    World,
    managed,
    run_status,
    summary,
)

from bot import packages_notice_views as nv
from bot import packages_views as pv
from bot.handlers import admin, admin_packages
from i18n import t, use_locale
from services.errors import InvalidOperation, ServiceError
from services.package_security import META_SECURITY
from services.packages import META_SETTINGS, MODES, PackagesService, PackagesSettings
from services.packages_notices import (
    DIGEST_HOUR,
    KINDS,
    LEVELS,
    MAX_UNDELIVERED,
    META_NOTICE,
    META_TOLD,
    PackagesDigest,
    PackagesEvent,
    PackagesNotice,
    RelayRunReport,
    event_json,
    read_event,
    route,
)
from services.relays import RelayPackagesRefused
from services.wizard import Item, StatusSnapshot
from utils import display_time as dt

pytestmark = pytest.mark.timeout(60)

ROOT = Path(__file__).resolve().parent.parent
DAY = 86400


@pytest.fixture(autouse=True)
def _here(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    async def private(*_: Any) -> bool:
        return True

    for module in (admin, admin_packages):
        monkeypatch.setattr(module, "ensure_private_callback", private)
    before = dt.zone()
    dt.use_zone(dt.parse_zone("UTC+3"))
    yield
    dt.use_zone(before)


def at(hour: int, day: int = 20) -> float:
    """*hour* of the display zone (UTC+3)."""
    return datetime(2026, 12, day, hour - 3, 5, tzinfo=UTC).timestamp()


@pytest.fixture
def world(tmp_path: Path) -> World:
    made = World(tmp_path, [managed(3, "ru3", summary(security=0, digest=""))])
    made.relays.relays[0].agent.last_status["packages"]["counts"]["other"] = 0
    return made


def status(world: World, relay_id: int = 3) -> dict[str, Any]:
    """The relay's packages summary: what its agent said last."""
    return next(r for r in world.relays.relays if r.id == relay_id).agent.last_status["packages"]


def restart(world: World) -> None:
    """The bot again, over the same database."""
    before = world.svc
    world.svc = PackagesService(
        store=world.meta, users=Users(), audit=world.audit,  # type: ignore[arg-type]
        wizard=world.wizard, relays=world.relays, tracked=world.tracked, check_path=world.check,
        reboot_flag=world.flag, reboot_pkgs=world.pkgs, clock=lambda: world.clock[0], timer=Timer())
    world.svc.notify, world.svc.report = before.notify, before.report


def _press(data: str) -> Any:
    callback = Callback(data)
    callback.from_user = SimpleNamespace(id=ADMIN)
    return callback


def kinds(world: World) -> list[str]:
    return ["digest" if isinstance(n, PackagesDigest) else n.kind for n in world.notices]


async def pass_(world: World) -> None:
    await world.tick()
    await world.settle()


# ── the matrix: how each kind comes to be, and at which level it is told ─────
async def _automatic(world: World, *answers: Any, traffic: list[bool | None] | None = None, others: bool = False) -> None:
    """The bot's own run on ru3, in the window (none here is set: started as the window would)."""
    from services.packages import QueueEntry

    if (await world.svc.settings()).mode != "auto_security":
        await world.mode("auto_security")
    if others:
        world.relays.relays.append(managed(5, "ru5", summary(security=0, digest="")))
    world.relays.statuses[3] = list(answers)
    if traffic is not None:
        world.relays.traffic[3] = traffic
    entries = [QueueEntry(3, "security", None)] + ([QueueEntry(5, "security", None)] if others else [])
    await world.svc._next(None, entries)
    await world.settle()


async def _failed(world: World) -> None:
    await _automatic(world, run_status("failed", reason="apt_failed"))


async def _unknown(world: World) -> None:
    await _automatic(world, run_status("ok", started_at=STARTED - DAY, unit="inactive"))


async def _traffic(world: World) -> None:
    await _automatic(world, run_status("ok"), traffic=[True, False], others=True)
    world.notices[:] = [n for n in world.notices if n.kind != "installed"]  # its own report, before


async def _corrected(world: World) -> None:
    gone = run_status("running", unit="failed", step="upgrade")
    await _automatic(world, gone, gone, gone, gone, gone, run_status("ok", installed=["openssl"]))
    world.notices[:] = [n for n in world.notices if n.kind != "failed"]  # what it corrects


async def _installed(world: World) -> None:
    await _automatic(world, run_status("ok", installed=["openssl", "libssl3"]))


async def _main_run(world: World, run: Any, *items: Item) -> None:
    assert await world.wizard.scheduled(run, StatusSnapshot(items=list(items)))


async def _warnings(world: World) -> None:
    run = replace(wizard_run(mode="packages"), origin="scheduled", state="succeeded", phase="plan", params={"scope": "security"})
    await _main_run(world, run, Item("yellow", "sources", "a source is broken"))


async def _moved(world: World) -> None:
    await world.svc.tell_security("ru3", 3, SimpleNamespace(owner="bot"))  # type: ignore[arg-type]


async def _skipped(world: World) -> None:
    status(world).update(repair=True, reboot_skip={"at": STARTED, "keys": ["dpkg_audit"]})
    await pass_(world)


async def _blocked(world: World) -> None:
    status(world).update(reboot_required=True, reboot_reasons=["kernel"], reboot_blocked=True)
    await pass_(world)


def _guard(**over: Any) -> dict[str, Any]:
    return {"owner": "bot", "choice": 5, "at": 5, "due_at": 0, "restored_at": 0, "names": ["openssl"], "why": "waiting", **over}


async def _back(world: World) -> None:
    status(world)["security"] = _guard(owner="ubuntu", restored_at=STARTED)
    await pass_(world)


async def _due(world: World) -> None:
    status(world).update(counts={"security": 1, "kernel": 0, "other": 0, "kernel_security": 0}, digest="",
                         security=_guard(due_at=int(world.clock[0]) + DAY))
    await pass_(world)


async def _updates(world: World) -> None:
    status(world).update(counts={"security": 1, "kernel": 0, "other": 2, "kernel_security": 0}, digest="new")
    await pass_(world)


async def _reboot(world: World) -> None:
    status(world).update(reboot_required=True, reboot_reasons=["glibc"])
    await pass_(world)


# kind → (how it comes to be, important)
CASES: dict[str, tuple[Any, bool]] = {
    "failed": (_failed, True), "unknown": (_unknown, True), "traffic": (_traffic, True), "corrected": (_corrected, True),
    "reboot_skipped": (_skipped, True), "reboot_blocked": (_blocked, True), "security_back": (_back, True),
    "security_due": (_due, True),
    "updates": (_updates, False), "reboot": (_reboot, False), "installed": (_installed, False),
    "warnings": (_warnings, False), "security_moved": (_moved, False),
}


def test_every_kind_has_its_row() -> None:
    assert set(CASES) == set(KINDS)
    assert {kind for kind, (_, important) in CASES.items() if important} == {k for k, weight in KINDS.items() if weight == "important"}


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("kind", list(CASES))
async def test_the_matrix(world: World, kind: str, level: str) -> None:
    happens, important = CASES[kind]
    await world.level(level)
    await happens(world)
    now = level == "all" or (important and level != "off")
    assert kinds(world) == ([kind] if now else [])
    # Told or kept quiet: once. Only «daily» still owes the ordinary ones, in one message.
    world.notices.clear()
    restart(world)
    await pass_(world)
    assert kinds(world) == []
    world.clock[0] = at(DIGEST_HOUR, 21)
    await pass_(world)
    # (Before the traffic stopped the run itself went well: an ordinary news of the day.)
    assert kinds(world) == (["digest"] if level == "daily" and (not important or kind == "traffic") else [])
    for told in world.notices:
        assert isinstance(told, PackagesDigest) and [one.name for one in told.hosts] in (["ru3"], ["main"])
    world.notices.clear()
    await world.level("all" if level != "all" else "daily")
    await pass_(world)
    world.clock[0] = at(DIGEST_HOUR, 22)
    await pass_(world)
    assert kinds(world) == [], "nothing old comes in a pack"


def test_a_kind_without_a_weight_raises() -> None:
    for level in LEVELS:
        with pytest.raises(ValueError, match="unknown kind"):
            route(level, "brand_new")


# ── the setting ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("old", ["off", "notify", "confirm", "auto_security"])
@pytest.mark.parametrize("owner", ["ubuntu", "bot"])
async def test_a_setting_of_an_earlier_version(world: World, old: str, owner: str) -> None:
    """The mode becomes one of two, the level «important»; nothing is installed, the owner stays."""
    world.meta.values[META_SETTINGS] = json.dumps({"mode": old, "window_start": 7, "window_hours": 4})
    choice = json.dumps({"owner": owner, "at": 5, "auto": "nored", "run": 1})
    world.meta.values[META_SECURITY] = choice
    world.write_check(digest="", counts={}, packages=[])
    settings = await world.svc.settings()
    assert settings.notices == "important" and (settings.window_start, settings.window_hours) == (7, 4)
    assert await world.svc.stored_mode() == ("auto_security" if old == "auto_security" else "manual")
    assert settings.mode == ("auto_security" if "auto_security" in (old,) or owner == "bot" else "manual")
    assert settings.security.owner == owner
    world.clock[0] = at(12)
    status(world)["security"] = _guard(owner=owner)
    await pass_(world)
    assert await world.svc.maybe_auto_main() is None
    assert world.wizard.starts == [] and not [c for c in world.relays.calls if c.startswith("upgrade")]
    assert world.meta.values[META_SECURITY] == choice and world.notices == []


async def test_the_level_is_apart_from_everything_else(world: World) -> None:
    """The bot installs the security updates: the mode is locked, the level is not (it was: the
    notices could not be switched off at all). The window's change keeps it."""
    world.meta.values[META_SECURITY] = json.dumps({"owner": "bot", "at": 5, "auto": "nored", "run": 1})
    with pytest.raises(InvalidOperation):
        await world.svc.set_mode(ADMIN, "manual")
    settings = await world.svc.set_notices(ADMIN, "off")
    assert (settings.notices, settings.mode, settings.security.owner) == ("off", "auto_security", "bot")
    await world.svc.set_window(ADMIN, 5, 2)
    settings = await world.svc.settings()
    assert (settings.notices, settings.window_start) == ("off", 5)
    assert await world.svc.stored_mode() == "manual", "the level's change keeps the admin's own mode"
    status(world)["security"] = _guard(due_at=int(world.clock[0]) + DAY)
    for happens in (_failed, _updates, _blocked, _due):
        await happens(world)
    assert world.notices == []


async def test_the_level_is_a_superadmins_and_audited(world: World) -> None:
    with pytest.raises(ServiceError):
        await world.svc.set_notices(2, "all")
    with pytest.raises(InvalidOperation) as caught:
        await world.svc.set_notices(ADMIN, "loud")
    assert caught.value.key == "packages_bad_level" and world.audit.rows == []
    await world.svc.set_notices(ADMIN, "daily")
    await world.svc.set_notices(ADMIN, "daily")
    (row,) = world.audit.rows
    assert row["action"] == "packages_settings_changed" and row["actor_user_id"] == ADMIN
    assert (row["details"]["changed"], row["details"]["notices"]) == ("notices", "daily")


async def test_an_older_bot_reads_what_this_one_stores(world: World) -> None:
    """A rollback: the marks and the setting keep their shape; the mode it does not know is its
    own default, «off» — nothing is installed."""
    await world.svc.set_notices(ADMIN, "all")
    await _updates(world)
    stored = json.loads(world.meta.values[META_SETTINGS])
    assert stored == {"mode": "manual", "window_start": 3, "window_hours": 2, "notices": "all"}
    assert "manual" not in ("off", "notify", "confirm", "auto_security") and set(MODES) == {"manual", "auto_security"}
    assert json.loads(world.meta.values[META_NOTICE]) == {"relay:3:updates": "new"}


@pytest.mark.parametrize("raw", ["{", "[]", '{"day": 7, "events": {}, "undelivered": "x", "troubles": [], "installed": 1}',
                                 '{"events": [1, {"kind": "nope"}], "undelivered": [{"kind": "failed", "report": {"kind": "x"}}, 5], '
                                 '"troubles": {"relay:3": {"kind": "?"}}, "installed": {"relay:3": "x"}}'])
async def test_a_damaged_store_breaks_nothing(world: World, raw: str) -> None:
    await world.level("daily")
    world.meta.values[META_TOLD] = raw
    world.meta.values[META_NOTICE] = "[1]"
    world.clock[0] = at(DIGEST_HOUR, 21)
    await _updates(world)
    assert kinds(world) == ["digest"] and await world.svc.troubles() == {}


# ── the daily message ────────────────────────────────────────────────────────
def four(tmp_path: Path) -> World:
    world = World(tmp_path, [managed(3, "ru3", summary(digest="")), managed(4, "ru4", summary(digest="", reboot=False)),
                             managed(5, "de5", summary(digest=""))])
    world.write_check(digest="")
    return world


async def test_four_servers_in_one_message(tmp_path: Path) -> None:
    world = four(tmp_path)
    world.clock[0] = at(12, 19)
    await world.level("daily")
    await pass_(world)
    world.write_check(digest="m1")
    status(world, 3).update(digest="r3")
    status(world, 4).update(digest="r4", reboot_required=True, reboot_reasons=["glibc"])
    await world.svc.tell_security("de5", 5, SimpleNamespace(owner="bot"))  # type: ignore[arg-type]
    for hour in (13, 18, 23):
        world.clock[0] = at(hour, 19)
        await pass_(world)
    world.clock[0] = at(DIGEST_HOUR - 1)
    await pass_(world)
    assert world.notices == [], "the morning is not here yet"
    world.clock[0] = at(DIGEST_HOUR)
    await pass_(world)
    (digest,) = world.notices
    assert isinstance(digest, PackagesDigest) and digest.same == ()
    assert [(one.name, one.updates, one.reboot, len(one.events)) for one in digest.hosts] == [
        ("main", True, False, 0), ("ru3", True, False, 0), ("ru4", True, True, 0), ("de5", False, False, 1)]
    for lang in ("ru", "en"):
        with use_locale(lang):
            text = nv.notice_text(digest)
        assert all(f"<b>{name}</b>" in text for name in ("main", "ru3", "ru4", "de5"))
    # The same day, a restart, the next morning without a change: nothing.
    restart(world)
    for moment in (at(10), at(20), at(DIGEST_HOUR, 21)):
        world.clock[0] = moment
        await pass_(world)
    assert len(world.notices) == 1
    # One changed at noon: it waits for the next morning, the others are only named.
    world.clock[0] = at(12, 21)
    status(world, 4).update(digest="r4b")
    await pass_(world)
    assert len(world.notices) == 1
    world.clock[0] = at(DIGEST_HOUR, 22)
    await pass_(world)
    last = world.notices[-1]
    assert isinstance(last, PackagesDigest)
    assert [one.name for one in last.hosts] == ["ru4"] and last.same == ("main", "ru3", "de5") and not last.hosts[0].reboot


async def test_the_morning_is_the_display_zones(tmp_path: Path) -> None:
    world = four(tmp_path)
    world.clock[0] = at(12, 19)
    await world.level("daily")
    dt.use_zone(dt.parse_zone("UTC-5"))
    status(world, 3).update(digest="r3")
    world.clock[0] = datetime(2026, 12, 20, 13, 0, tzinfo=UTC).timestamp()  # 08:00 there, 16:00 in UTC+3
    await pass_(world)
    assert world.notices == []
    world.clock[0] = datetime(2026, 12, 20, 14, 0, tzinfo=UTC).timestamp()
    await pass_(world)
    assert kinds(world) == ["digest"]
    # To the west: that day is told already, whatever the date is there.
    dt.use_zone(dt.parse_zone("UTC-12"))
    status(world, 3).update(digest="r3b")
    await pass_(world)
    assert kinds(world) == ["digest"]


async def test_the_daily_message_that_nobody_got_is_sent_again(tmp_path: Path) -> None:
    world = four(tmp_path)
    world.clock[0] = at(12, 19)
    await world.level("daily")
    status(world, 3).update(digest="r3")
    await world.svc.tell_security("de5", 5, SimpleNamespace(owner="bot"))  # type: ignore[arg-type]
    telegram = Telegram(world)
    world.clock[0] = at(DIGEST_HOUR)
    await pass_(world)
    restart(world)
    await pass_(world)
    assert telegram.tried == 2 and world.notices == []
    telegram.down = False
    await pass_(world)
    await pass_(world)
    (digest,) = world.notices
    assert isinstance(digest, PackagesDigest) and [one.name for one in digest.hosts] == ["ru3", "de5"]


# ── Telegram down ────────────────────────────────────────────────────────────
class Telegram:
    """The bot layer over *world*: nobody gets anything while it is *down*."""

    def __init__(self, world: World) -> None:
        self.down, self.tried = True, 0
        notify, report = world.svc.notify, world.svc.report
        assert notify is not None and report is not None

        async def flaky_notify(told: Any) -> None:
            self.tried += 1
            if self.down:
                raise RuntimeError("no admin got it")
            await notify(told)

        async def flaky_report(rep: RelayRunReport) -> Any:
            if self.down and rep.kind != "progress":
                raise RuntimeError("Telegram is down")
            return await report(rep)

        world.svc.notify, world.svc.report = flaky_notify, flaky_report


@pytest.mark.parametrize("kind", ["failed", "unknown", "traffic", "corrected", "reboot_skipped", "reboot_blocked", "security_back",
                                  "security_due"])
async def test_nothing_important_is_lost_while_telegram_is_down(world: World, kind: str) -> None:
    telegram = Telegram(world)
    await CASES[kind][0](world)
    assert world.notices == [] and telegram.tried
    restart(world)
    await pass_(world)
    telegram.down = False
    await pass_(world)
    assert kind in kinds(world) and len(set(kinds(world))) == len(kinds(world))
    count = len(world.notices)
    restart(world)
    await pass_(world)
    assert len(world.notices) == count, "told once"
    for told in world.notices:
        if isinstance(told, PackagesEvent):
            assert told.late and dt.when(told.at) in nv.notice_text(told), "it says when it happened"


async def test_what_was_not_delivered_goes_by_the_level_of_now(world: World) -> None:
    telegram = Telegram(world)
    await _failed(world)
    await world.level("off")
    telegram.down = False
    await pass_(world)
    assert world.notices == [] and json.loads(world.meta.values[META_TOLD])["undelivered"] == []


async def test_what_was_not_delivered_is_bounded_and_the_important_stays(world: World) -> None:
    await world.level("all")
    Telegram(world)
    await _failed(world)
    for _ in range(MAX_UNDELIVERED + 5):
        await _moved(world)
    kept = json.loads(world.meta.values[META_TOLD])["undelivered"]
    assert len(kept) == MAX_UNDELIVERED and "failed" in [one["kind"] for one in kept]
    world.clock[0] += 8 * DAY
    await pass_(world)
    assert json.loads(world.meta.values[META_TOLD])["undelivered"] == [], "a week later it is no news"


def test_a_stored_event_reads_back() -> None:
    run = {"state": "failed", "reason": "unit", "installed": ["a"] * 5000, "tail": ["x" * 9000], "end": {"result": "oom-kill"}}
    report = RelayRunReport("done", 3, "ru3", "all", None, None, run=run, remaining=2, waiting=True)
    event = PackagesEvent("failed", 5, "ru3", 3, count=1, report=report)
    data = json.loads(json.dumps(event_json(event)))
    back = read_event(data)
    assert back is not None and back.report is not None and len(json.dumps(data)) < 10_000
    assert replace(back, report=None) == replace(event, report=None)
    assert replace(back.report, run={}) == replace(report, run={}) and back.report.run["end"] == run["end"]


# ── a run an admin started ───────────────────────────────────────────────────
@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("state", ["ok", "noop", "failed"])
async def test_an_admins_run_reports_at_every_level(world: World, level: str, state: str) -> None:
    await world.level(level)
    world.relays.statuses[3] = [run_status("running", step="upgrade"), run_status(state)]
    await world.svc.start_relays(ADMIN, [3], "all", chat_id=10, message_id=20)
    await world.settle()
    assert {(r.chat_id, r.message_id) for r in world.reports} == {(10, 20)}
    assert [(r.kind, r.run.get("step")) for r in world.reports[:2]] == [("progress", "starting"), ("progress", "upgrade")]
    assert [r.kind for r in world.reports[2:]] == ["done"]
    assert world.notices == []


async def test_an_admins_report_that_could_not_be_sent_comes_later(world: World) -> None:
    await world.level("off")
    telegram = Telegram(world)
    world.relays.statuses[3] = [run_status("ok", installed=["openssl"])]
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    assert [r.kind for r in world.reports] == ["progress"]
    world.reports.clear()
    restart(world)
    telegram.down = False
    await pass_(world)
    await pass_(world)
    assert [(r.kind, r.chat_id, r.run["installed"]) for r in world.reports] == [("done", ADMIN, ["openssl"])]


async def test_a_refused_run_of_an_admin_says_so_at_once(world: World) -> None:
    await world.level("off")
    world.relays.upgrade[3] = RelayPackagesRefused("no dns", refused="dns", relay="ru3")
    await world.svc.start_relays(ADMIN, [3], "all", chat_id=10, message_id=20)
    await world.settle()
    assert [r.kind for r in world.reports] == ["progress", "refused"] and world.notices == []


# ── the list of the bot's own run ────────────────────────────────────────────
@pytest.mark.parametrize("actor", [None, ADMIN], ids=["the_bots", "an_admins"])
@pytest.mark.parametrize("restarted", [False, True])
async def test_the_list_a_run_left_is_not_news(world: World, actor: int | None, restarted: bool) -> None:
    """The set got shorter because it was installed: told as «updates» it was, every time."""
    await world.level("all")
    await _updates(world)
    world.notices.clear()
    if actor is None:
        await _installed(world)
    else:
        world.relays.statuses[3] = [run_status("ok", installed=["openssl"])]
        await world.svc.start_relays(actor, [3], "security", chat_id=10, message_id=20)
        await world.settle()
    if restarted:
        restart(world)
    status(world).update(digest="shorter", checked_at=STARTED + 60)
    await pass_(world)
    assert "updates" not in kinds(world)
    status(world).update(digest="tomorrow", checked_at=STARTED + DAY)
    await pass_(world)
    assert kinds(world)[-1] == "updates", "a new one is"


async def test_the_list_a_run_left_on_main_is_not_news(world: World) -> None:
    await world.level("all")
    world.write_check(digest="before")
    await pass_(world)
    world.notices.clear()
    created = datetime.fromtimestamp(world.clock[0], UTC)
    run = replace(wizard_run(mode="packages"), state="succeeded", phase="execute", params={"scope": "all"}, created_at=created.isoformat())
    await world.wizard.after["packages"](run)
    await world.wizard.finished["packages"](run)
    world.write_check(digest="after", checked_at=int(created.timestamp()) + 60)
    await pass_(world)
    assert world.notices == []


async def test_a_run_with_nothing_to_install_hides_nothing(world: World) -> None:
    await world.level("all")
    world.relays.statuses[3] = [run_status("noop")]
    await world.svc.start_relays(ADMIN, [3], "security")
    await world.settle()
    status(world).update(checked_at=STARTED + 60)
    await _updates(world)
    assert kinds(world) == ["updates"]


# ── main's run in the window ─────────────────────────────────────────────────
async def test_mains_own_run_at_each_level(world: World) -> None:
    created = datetime.fromtimestamp(world.clock[0], UTC)
    run = replace(wizard_run(mode="packages"), origin="scheduled", state="succeeded", phase="execute", params={"scope": "security"},
                  created_at=created.isoformat())
    world.check.with_name("run.json").write_text(
        json.dumps({"state": "ok", "started_at": int(created.timestamp()) + 5, "installed": ["a", "b", "c"]}), encoding="utf-8")
    await _main_run(world, run)
    assert world.notices == [], "«important»: it went well"
    await world.level("all")
    await _main_run(world, run)
    (event,) = world.notices
    assert isinstance(event, PackagesEvent) and (event.kind, event.name, event.count) == ("installed", "main", 3)
    assert ": 3." in nv.notice_text(event)
    world.check.with_name("run.json").write_text(json.dumps({
        "state": "failed", "started_at": int(created.timestamp()) + 5, "failed_step": "upgrade", "done": 2, "planned": 9}), encoding="utf-8")
    failed = replace(run, state="failed")
    assert await world.wizard.finished["packages"](failed) is not None
    await _main_run(world, failed)
    assert kinds(world) == ["installed", "failed"]
    rows = nv.notice_keyboard(world.notices[-1]).inline_keyboard
    assert [b.callback_data for row in rows for b in row] == [
        "pkg:fix:main:security", f"wiz:log:{run.id}", "pkg:h:main", "note:ok", "pkg:ntf"]
    # Cancelled by hand: whoever did it knows.
    await _main_run(world, replace(run, state="cancelled"))
    assert len(world.notices) == 2


async def test_mains_failure_nobody_got_is_brought_again_by_the_wizard(world: World) -> None:
    Telegram(world)
    run = replace(wizard_run(mode="packages"), origin="scheduled", state="failed", phase="execute", params={"scope": "security"})
    assert await world.wizard.scheduled(run, StatusSnapshot()) is False
    assert json.loads(world.meta.values.get(META_TOLD, "{}")).get("undelivered", []) == []


# ── the screen ───────────────────────────────────────────────────────────────
async def test_the_screen_shows_what_the_bot_did_not_write(world: World) -> None:
    await world.level("off")
    await _failed(world)
    await _skipped(world)
    assert world.notices == []

    async def screen() -> str:
        return pv.packages_text(None, await world.svc.relays_overview(), await world.svc.settings(), troubles=await world.svc.troubles())

    text = await screen()
    assert text.count("⚠️ ru3:") == 2 and t("packages_notices_short_off") in text
    (relay, host), = await world.svc.relays_overview()
    assert host is not None
    page = pv.host_text(host, relay.name, trouble=(await world.svc.troubles())["relay:3"])
    assert page.count("⚠️ ") >= 2
    # Finished by hand: the next run went well, dpkg is clean again.
    status(world).update(repair=False)
    world.relays.statuses[3] = [run_status("ok")]
    await world.svc.start_relays(ADMIN, [3], "all")
    await world.settle()
    assert "⚠️" not in await screen()


async def test_a_failure_is_over_when_nothing_is_left_to_install(world: World) -> None:
    status(world).update(counts={"security": 1, "kernel": 0, "other": 0, "kernel_security": 0}, digest="x")
    await _failed(world)
    assert (await world.svc.troubles())["relay:3"].kind == "failed"
    status(world).update(counts={}, digest="", checked_at=int(world.clock[0]) + 60)
    assert await world.svc.troubles() == {}


def test_the_level_screen() -> None:
    off = PackagesSettings(notices="off")
    for lang in ("ru", "en"):
        with use_locale(lang):
            text = nv.levels_text(off)
            assert all(nv.level_name(level) in text for level in LEVELS) and t("packages_notices_off_bot") not in text
            bot = replace(off, security=replace(off.security, owner="bot"))
            assert t("packages_notices_off_bot") in nv.levels_text(bot)
            assert t("packages_notices_off_bot") not in nv.levels_text(replace(bot, notices="important"))
    rows = nv.levels_keyboard(off).inline_keyboard
    assert [row[0].callback_data for row in rows] == [*(f"pkg:ntf:{level}" for level in LEVELS), "pkg:menu"]
    assert [row[0].text.startswith("✅") for row in rows] == [False, False, False, True, False]
    data = [b.callback_data for row in pv.packages_keyboard(None, [], off).inline_keyboard for b in row]
    assert "pkg:ntf" in data


async def test_the_level_is_chosen_without_a_code(world: World) -> None:
    services = SimpleNamespace(packages=world.svc, users=People(True), totp=FakeTotp(True), wizard=None)
    callback = _press("pkg:ntf:daily")
    await admin_packages.packages_notices_set(callback, services)  # type: ignore[arg-type]
    assert (await world.svc.settings()).notices == "daily"
    services.users = People(False)
    await admin_packages.packages_notices_set(_press("pkg:ntf:off"), services)  # type: ignore[arg-type]
    assert (await world.svc.settings()).notices == "daily"


# ── «✅ Понял» ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("data", ["note:ok", "admin:anomaly:dismiss", "admin:warp:alert:dismiss"])
async def test_the_button_takes_the_message_away(data: str) -> None:
    from aiogram.exceptions import TelegramBadRequest

    from bot.notice_buttons import DISMISS_CALLBACKS

    assert data in DISMISS_CALLBACKS

    class Message:
        chat = SimpleNamespace(id=ADMIN, type="private")

        def __init__(self, old: bool) -> None:
            self.old, self.done = old, []

        async def delete(self) -> None:
            if self.old:
                raise TelegramBadRequest(method=None, message="message can't be deleted")  # type: ignore[arg-type]
            self.done.append("deleted")

        async def edit_reply_markup(self, reply_markup: Any = None) -> None:
            self.done.append(f"keyboard {reply_markup}")

    for old, done in ((False, ["deleted"]), (True, ["keyboard None"])):
        message, callback = Message(old), _press(data)
        callback.message = message  # type: ignore[assignment]
        await admin.notice_dismiss(callback)  # type: ignore[arg-type]
        assert message.done == done


# ── THE one way out ──────────────────────────────────────────────────────────
SENDERS = {"notify", "broadcast_to_admins", "deliver_to_admins", "send_message", "scheduled_alert", "send_document", "answer"}
SECTION = [*sorted((ROOT / "services").glob("package*.py")), *sorted((ROOT / "bot").glob("packages_*.py")),
           ROOT / "bot/handlers/admin_packages.py"]


def _calls(tree: ast.AST) -> Iterator[tuple[str, str]]:
    """(the function a call stands in, the name it calls)."""
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            for node in ast.walk(function):
                if isinstance(node, ast.Call):
                    name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                    yield function.name, name


def test_nothing_in_the_section_sends_past_the_gate() -> None:
    """Every message to the admins leaves through PackagesNotices._send, which asked route() first.
    The others answer somebody: the report of a run an admin started, a handler's reply."""
    allowed = {
        ("packages_notices.py", "_send", "notify"),               # THE gate
        ("packages_report.py", "__call__", "send_message"),       # into the chat of the admin who started the run
        ("admin_packages.py", "packages_ai", "answer"),           # the question the admin asked for
        ("admin_packages.py", "packages_label_name", "answer"),   # the typed package's label
    }
    found = {(path.name, function, name) for path in SECTION for function, name in _calls(ast.parse(path.read_text(encoding="utf-8")))
             if name in SENDERS}
    assert found == allowed
    gate = ast.parse((ROOT / "services/packages_notices.py").read_text(encoding="utf-8"))
    senders = {function for function, name in _calls(gate) if name == "_send"}
    assert senders == {"tell", "_states", "_digest"}
    assert senders <= {function for function, name in _calls(gate) if name == "route"}, "each asks for the level first"
    # The bot layer: its wiring is the only place that hands a notice of the section to Telegram.
    app = (ROOT / "bot/app.py").read_text(encoding="utf-8")
    assert app.count("packages_notice_text(") == 1 and app.count("packages_service.notify = ") == 1


def test_every_kind_the_section_makes_has_a_weight() -> None:
    made = set()
    for path in SECTION:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in ("PackagesNotice", "PackagesEvent") \
                    and node.args and isinstance(node.args[0], ast.Constant):
                made.add(node.args[0].value)
    assert made <= set(KINDS)


@pytest.mark.parametrize("lang", ["ru", "en"])
async def test_every_kind_has_a_text_and_the_two_buttons(world: World, lang: str) -> None:
    seen = set()
    await world.level("all")
    for kind, (happens, _) in CASES.items():
        made = World(world.check.parent, [managed(3, "ru3", summary(security=0, digest=""))])
        await made.level("all")
        await happens(made)
        with use_locale(lang):
            for told in made.notices:
                text = nv.notice_text(told)
                assert ("ru3" in text or "main" in text) and "packages_" not in text
                assert [b.callback_data for b in nv.notice_keyboard(told).inline_keyboard[-1]] == ["note:ok", "pkg:ntf"]
                if isinstance(told, PackagesNotice | PackagesEvent):
                    seen.add(told.kind)
        assert kind in seen
    assert seen == set(KINDS)
