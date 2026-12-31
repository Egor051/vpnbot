"""The bot hands out the slots of the relays' scheduled reboots by itself
(services/relay_reboot_slots.py, docs/relay.md «Scheduled reboot»)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bot.keyboards.admin_relays import relay_reboot_keyboard
from i18n import t
from relay_fakes import pair
from repositories.relays import REBOOT_SLOTS_META_KEY
from services.relay_reboot import SlotPlan, plan_slots, reboot_clock, reboot_status_of
from services.relay_reboot_slots import META_TOLD, RETRY_SECONDS, RelayRebootSlots, clash_text
from services.relay_ssh import AgentReply, RelaySshError
from services.relays import AGENT_REBOOT_OFFSET
from test_relay import ADMIN
from test_relay_agents import PUBLIC_HOST, RELAY_IP, TARGET, World, _hello
from test_relay_reboot import _facts, _ok_set

pytestmark = pytest.mark.timeout(60)
# The day before the reboots of the 20th, far from every slot.
QUIET = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


# ── the plan (pure) ───────────────────────────────────────────────────────────


def _relay(relay_id: int, offset: int | None, source: str = "env") -> Any:
    status = {"reboot": {"offset_min": offset, "source": source}} if offset is not None else {}
    return SimpleNamespace(id=relay_id, agent=SimpleNamespace(last_status=status))


def _default(*ids: int) -> list[Any]:
    return [_relay(relay_id, 30, "default") for relay_id in ids]


def test_three_relays_on_the_default_get_the_order_of_the_bot() -> None:
    assert plan_slots(_default(1, 2, 3), None, {}).moves == {1: 30, 2: 60, 3: 90}
    assert plan_slots(_default(1, 2, 3), 1, {}).moves == {2: 30, 3: 60, 1: 90}, "the spare server last"


def test_what_the_bot_set_stays_the_second_time() -> None:
    relays = [_relay(1, 90), _relay(2, 30), _relay(3, 60)]
    assert plan_slots(relays, 1, {1: 90, 2: 30, 3: 60}).moves == {}
    assert plan_slots(relays, 1, {}) == SlotPlan({}, {}, {1: 90, 2: 30, 3: 60}), "nor are the admin's own touched"
    assert plan_slots([], None, {}).moves == {}


def test_a_slot_of_the_admin_stays_and_the_others_go_around_it() -> None:
    # 2 has 30 by hand, where 1 would go: 1 takes the place 2 left.
    assert plan_slots([*_default(1), _relay(2, 30), *_default(3)], None, {}).moves == {1: 60, 3: 90}
    # By hand after every place: the spare server goes after it.
    assert plan_slots([*_default(1, 2), _relay(3, 200)], 1, {}).moves == {2: 30, 1: 230}
    assert plan_slots([*_default(1, 2), _relay(3, 350)], 1, {}).moves == {2: 30, 1: 360}, "360 at most"
    # By hand at the very end: nothing comes after it, so the latest slot nobody has, and it stays.
    assert plan_slots([*_default(1, 2), _relay(3, 360)], 1, {}).moves == {2: 30, 1: 330}
    assert plan_slots([_relay(1, 360), _relay(2, 330), _relay(3, 360)], 1, {1: 360}).moves == {1: 300}
    assert plan_slots([_relay(1, 330), _relay(2, 30), _relay(3, 360)], 1, {1: 330, 2: 30}).moves == {}
    # The spare server's own, by hand, is not the last one: still not touched.
    assert plan_slots([_relay(1, 10), *_default(2)], 1, {}).moves == {2: 30}


def test_of_two_on_one_slot_the_admins_stays_and_the_bots_moves() -> None:
    assert plan_slots([_relay(1, 60), _relay(2, 60)], None, {1: 60}).moves == {1: 30}
    # Both the bot's: the first keeps it.
    assert plan_slots([_relay(1, 60), _relay(2, 60)], None, {1: 60, 2: 60}).moves == {2: 30}
    # Only the one in the way moves; the third keeps a slot that is nobody else's.
    assert plan_slots([_relay(1, 30), _relay(2, 30), _relay(3, 120)], None, {1: 30, 2: 30, 3: 120}).moves == {2: 60}
    # What the bot set and the admin changed by hand is the admin's.
    assert plan_slots([_relay(1, 60), _relay(2, 60)], None, {1: 30, 2: 60}).moves == {2: 30}


def test_two_slots_of_the_admin_on_one_time_are_only_told() -> None:
    plan = plan_slots([_relay(1, 60), _relay(2, 60), _relay(3, 90)], None, {})
    assert plan.moves == {} and plan.clashes == {60: (1, 2)}
    # A third one there that is the bot's moves away; the two are still told.
    plan = plan_slots([_relay(1, 60), _relay(2, 60), _relay(3, 60)], None, {3: 60})
    assert plan.moves == {3: 90} and plan.clashes == {60: (1, 2)}


def test_a_relay_without_the_facts_keeps_its_place() -> None:
    unknown, invalid = _relay(2, None), SimpleNamespace(id=4, agent=SimpleNamespace(last_status={
        "reboot": {"offset_min": None, "source": "invalid"}}))
    plan = plan_slots([*_default(1), unknown, *_default(3), invalid], None, {})
    assert plan.moves == {1: 30, 3: 90}
    assert plan_slots([unknown, invalid, SimpleNamespace(id=9, agent=None)], None, {}).moves == {}


def test_no_two_ever_share_a_slot() -> None:
    """Every mix of three relays on seven slots, by hand, the bot's or default: afterwards nobody the
    bot may move shares a slot, the second look does nothing, and the spare server is the last one
    unless another has the last slot there is."""
    kinds = [(30, "default", False), *((slot, "env", own) for slot in (30, 60, 90, 120, 330, 360) for own in (True, False))]
    for first in kinds:
        for second in kinds:
            for third in kinds:
                facts = {i: fact for i, fact in enumerate((first, second, third), 1)}
                own = {i: slot for i, (slot, _, mine) in facts.items() if mine}
                for last in (None, 1, 3):
                    plan = plan_slots([_relay(i, slot, source) for i, (slot, source, _) in facts.items()], last, own)
                    after = {i: plan.moves.get(i, slot) for i, (slot, _, _) in facts.items()}
                    hand = {i for i, (_, source, mine) in facts.items() if source == "env" and not mine}
                    assert not hand & plan.moves.keys(), facts
                    for i in facts.keys() - hand:
                        assert all(after[i] != after[other] for other in facts if other != i), (facts, last, after)
                    if last in plan.moves and all(after[i] < 360 for i in facts if i != last):
                        assert after[last] == max(after.values()), (facts, last, after)
                    again = plan_slots([_relay(i, slot) for i, slot in after.items()], last, {**own, **plan.moves})
                    assert again.moves == {}, (facts, last, after)


# ── the bot ───────────────────────────────────────────────────────────────────


class Slots:
    """The part of the bot that hands the slots out, over the relays of a test world."""

    def __init__(self, world: Any) -> None:
        self.world = world
        self.now, self.mono = QUIET, 1000.0
        self.busy: str | None = None
        self.offline = False
        self.said: list[tuple[str, Any]] = []
        # The hosts whose agent does not answer.
        self.dead: set[int] = set()
        self.boot()

    def boot(self) -> None:
        self.slots = RelayRebootSlots(
            self.world.service, store=self.world.db, busy=self._busy, notify=self._notify,
            monotonic=lambda: self.mono, now=lambda: self.now,
        )

    async def _busy(self) -> str | None:
        return self.busy

    async def _notify(self, text: str, markup: Any) -> None:
        if self.offline:
            raise RuntimeError("Telegram: Bad Gateway")
        self.said.append((text, markup))

    async def look(self) -> list[str]:
        """A pass of the health loop; the slots that were sent to the relays."""
        self.world.sent.clear()
        await self.slots.observe((), {})
        assert self.slots._task is not None
        await self.slots._task
        return [r.removeprefix("reboot-offset-set minutes=") for r in self.world.sent if r.startswith("reboot-offset-set ")]

    def take(self) -> list[str]:
        texts = [text for text, _ in self.said]
        self.said.clear()
        return texts

    async def offsets(self) -> dict[str, tuple[int | None, str]]:
        found = {}
        for relay in await self.world.relay_repo.list_all():
            status = reboot_status_of(relay.agent.last_status)
            assert status is not None
            found[relay.name] = (status.offset_min, status.source)
        return found


@pytest.fixture
async def bot(tmp_path: Path) -> Any:
    """Three relays paired before the bot gave slots: all on the default one."""
    world: Any = await World(tmp_path).start()
    world.sent = []
    world.client.replies["hello"] = _hello(agent=str(AGENT_REBOOT_OFFSET), reboot={**_facts(30), "source": "default"})
    original = world.client.call

    async def call(host: str, port: int, request: str, **kw: Any) -> AgentReply:
        world.sent.append(request)
        if request.startswith("reboot-offset-set "):
            if request in world.refused:
                raise RelaySshError("connect timeout", key="relay_ssh_timeout")
            world.client.replies["reboot-offset-set"] = _ok_set(int(request.rsplit("=", 1)[1]))
        return await original(host, port, request, **kw)

    world.client.call = call
    world.refused = set()
    for name in ("he2", "ru2", "ru3"):
        issued = await world.service.issue_new(ADMIN, name=name, host=PUBLIC_HOST, target_host=TARGET)
        relay = (await pair(world.service, ADMIN, issued.pairing.id, f"{RELAY_IP}:22")).relay
        await world.relay_repo.patch_agent_status(relay.id, "reboot", {**_facts(30), "source": "default"})
    await world.db.set_meta(REBOOT_SLOTS_META_KEY, "")
    world.audit.rows.clear()
    slots = Slots(world)
    yield slots
    await slots.slots.shutdown()
    await world.close()


async def _by_hand(bot: Slots, name: str, minutes: int) -> int:
    relay = next(r for r in await bot.world.relay_repo.list_all() if r.name == name)
    await bot.world.service.set_reboot_offset(ADMIN, relay.id, minutes)
    return relay.id


async def test_three_relays_on_the_default_get_their_slots_once(bot: Slots) -> None:
    assert await bot.look() == ["30", "60", "90"]
    assert await bot.offsets() == {"he2": (30, "env"), "ru2": (60, "env"), "ru3": (90, "env")}
    [text] = bot.take()
    lines = text.splitlines()
    assert lines[0] == t("relay_reboot_auto_title", main=reboot_clock(0))
    assert "he2" in lines[1] and lines[1].startswith("☑️") and "ru2" in lines[2] and "ru3" in lines[3]
    assert lines[2].startswith("✅") and reboot_clock(60) in lines[2] and t("relay_reboot_own_why") in text
    assert t("relay_reboot_own_later") not in text
    rows = [r for r in bot.world.audit.rows if r["action"] == "relay_reboot_offset_set"]
    assert [(r["actor_user_id"], r["details"]["minutes"], r["details"]["auto"]) for r in rows] == [
        (None, 30, True), (None, 60, True), (None, 90, True)], "the bot itself: no user in the audit"
    # Every later pass, and the bot after a restart: nothing.
    assert await bot.look() == []
    bot.boot()
    assert await bot.look() == [] and bot.take() == []


async def test_the_spare_server_goes_last(bot: Slots, monkeypatch: pytest.MonkeyPatch) -> None:
    spare = next(r.id for r in await bot.world.relay_repo.list_all() if r.name == "he2")

    async def last() -> int:
        return spare

    monkeypatch.setattr(bot.world.service, "_last_to_reboot", last)
    assert await bot.look() == ["30", "60", "90"]
    assert await bot.offsets() == {"ru2": (30, "env"), "ru3": (60, "env"), "he2": (90, "env")}


async def test_a_slot_set_by_hand_is_kept(bot: Slots) -> None:
    await _by_hand(bot, "ru2", 30)
    assert await bot.look() == ["60", "90"]
    assert await bot.offsets() == {"he2": (60, "env"), "ru2": (30, "env"), "ru3": (90, "env")}
    [text] = bot.take()
    assert "ru2" not in text
    # Later the admin puts ru3 on the bot's slot of he2: the bot's own gives way.
    await _by_hand(bot, "ru3", 60)
    assert await bot.look() == ["90"]
    assert await bot.offsets() == {"he2": (90, "env"), "ru2": (30, "env"), "ru3": (60, "env")}


async def test_a_relay_that_does_not_answer_gets_its_slot_later(bot: Slots) -> None:
    bot.world.refused = {"reboot-offset-set minutes=90"}
    assert await bot.look() == ["30", "60", "90"]
    [text] = bot.take()
    assert text.count("⚠️") == 2 and t("relay_reboot_own_later") in text
    assert (await bot.offsets())["ru3"] == (30, "default")
    # Not before half an hour is over, however many passes there are; then only that one.
    bot.mono += RETRY_SECONDS - 1
    assert await bot.look() == []
    bot.mono += 1
    assert await bot.look() == ["90"] and bot.take() == [], "still silent: not told again"
    bot.world.refused = set()
    assert await bot.look() == []
    bot.mono += RETRY_SECONDS
    assert await bot.look() == ["90"]
    [text] = bot.take()
    assert "ru3" in text and "ru2" not in text
    assert await bot.look() == []


async def test_nothing_while_something_else_goes_on(bot: Slots) -> None:
    """The update of a relay, a drill, the names at the spare server: FailoverStart.busy."""
    bot.busy = "ft_busy_relay"
    assert await bot.look() == [] and bot.take() == []
    bot.busy = None
    assert await bot.look() == ["30", "60", "90"]


@pytest.mark.parametrize(("day", "clock", "given"), [
    (19, "23:59", True), (20, "00:01", False), (20, "00:59", False), (20, "01:05", False),
    # After its own slot of today: the new one is still to come, it would reboot twice.
    (20, "01:31", False), (20, "02:29", False), (20, "02:31", True), (20, "12:00", True),
], ids=["an-hour-before-main", "main-soon", "main-now", "relays-soon", "relays-done", "new-slot-soon", "all-done", "noon"])
async def test_not_within_an_hour_of_a_reboot(bot: Slots, day: int, clock: str, given: bool) -> None:
    hour, minute = map(int, clock.split(":"))
    bot.now = datetime(2026, 12, day, hour, minute, tzinfo=UTC)
    assert await bot.look() == (["30", "60", "90"] if given else [])


@pytest.mark.parametrize(("clock", "given"), [("00:01", False), ("01:31", False), ("03:00", False), ("04:21", False), ("04:51", True)],
                         ids=["before", "its-slot-is-over", "far-from-all", "new-slot-soon", "all-done"])
async def test_no_relay_reboots_twice_on_one_day(bot: Slots, monkeypatch: pytest.MonkeyPatch, clock: str, given: bool) -> None:
    """he2, the spare server, has run its 01:30; ru3 runs at 04:20 by hand, so he2 is to go to 04:50. Hours lie
    between the slots, but not before the last of them is over."""
    for name, minutes in (("ru2", 60), ("ru3", 200)):
        await _by_hand(bot, name, minutes)
    spare = next(r.id for r in await bot.world.relay_repo.list_all() if r.name == "he2")

    async def last() -> int:
        return spare

    monkeypatch.setattr(bot.world.service, "_last_to_reboot", last)
    hour, minute = map(int, clock.split(":"))
    bot.now = datetime(2026, 12, 20, hour, minute, tzinfo=UTC)
    assert await bot.look() == (["230"] if given else [])


async def test_two_slots_of_the_admin_on_one_time_are_told_once(bot: Slots) -> None:
    first = await _by_hand(bot, "he2", 120)
    second = await _by_hand(bot, "ru2", 120)
    assert await bot.look() == ["90"], "the third one is on the default slot: it gets its place, theirs stay"
    texts, markups = [text for text, _ in bot.said], [markup for _, markup in bot.said]
    assert texts[0] == clash_text({120: (first, second)}, {first: "he2", second: "ru2"}) and "he2, ru2" in texts[0]
    button = markups[0].inline_keyboard[0][0]
    assert button.callback_data in {b.callback_data for row in relay_reboot_keyboard(first, can_set=True).inline_keyboard for b in row}
    bot.take()
    bot.boot()
    assert await bot.look() == [] and bot.take() == [], "once, also after a restart"
    assert (await bot.offsets())["he2"] == (120, "env")
    # Apart, and together again: that is news.
    await _by_hand(bot, "ru2", 150)
    assert await bot.look() == [] and bot.take() == []
    await _by_hand(bot, "ru2", 120)
    assert await bot.look() == [] and len(bot.take()) == 1


async def test_the_slots_of_the_button_are_the_bots(bot: Slots) -> None:
    await _by_hand(bot, "he2", 120)
    await _by_hand(bot, "ru2", 60)
    await bot.world.service.auto_reboot_offsets(ADMIN)
    assert await bot.world.relay_repo.own_reboot_slots() == {
        r.id: slot for r, slot in zip(await bot.world.relay_repo.list_all(), (30, 60, 90), strict=True)}
    # Set to the very same time by hand: the admin's from now on.
    ru3 = await _by_hand(bot, "ru3", 90)
    assert ru3 not in await bot.world.relay_repo.own_reboot_slots()


async def test_a_message_telegram_did_not_take_is_sent_later(bot: Slots) -> None:
    bot.offline = True
    assert await bot.look() == ["30", "60", "90"] and bot.take() == []
    bot.offline = False
    bot.boot()
    assert await bot.look() == [] and len(bot.take()) == 1
    assert await bot.look() == [] and bot.take() == []


@pytest.mark.parametrize("raw", ["{", "[]", '{"clash": 7, "unsent": [["x"], [1, 2], null]}', '{"unsent": 5}'])
async def test_a_damaged_memory_is_an_empty_one(bot: Slots, raw: str) -> None:
    await bot.world.db.set_meta(META_TOLD, raw)
    await bot.world.db.set_meta(REBOOT_SLOTS_META_KEY, raw)
    assert await bot.look() == ["30", "60", "90"] and len(bot.take()) == 1


async def test_the_slots_of_a_removed_relay_are_forgotten(bot: Slots) -> None:
    await bot.look()
    repo = bot.world.relay_repo
    gone = next(r for r in await repo.list_all() if r.name == "ru2")
    bot.world.client.replies["uninstall"] = AgentReply(0, {"ok": True, "uninstall": {"ok": True}})
    await bot.world.service.delete(ADMIN, gone.id, with_keys=False)
    await repo.set_own_reboot_slot(next(r.id for r in await repo.list_all() if r.name == "ru3"), 60)
    assert sorted((await repo.own_reboot_slots()).values()) == [30, 60]
    assert str(gone.id) not in json.loads(await bot.world.db.get_meta(REBOOT_SLOTS_META_KEY))


async def test_a_failed_look_waits_like_a_failed_relay(bot: Slots, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def broken(slots: Any) -> Any:
        nonlocal calls
        calls += 1
        raise RuntimeError("the database is locked")

    monkeypatch.setattr(bot.world.service, "give_reboot_slots", broken)
    await bot.look()
    await bot.look()
    assert calls == 1


async def test_a_look_after_the_start_without_the_health_loop(bot: Slots) -> None:
    waits: list[float] = []

    async def sleep(delay: float) -> None:
        waits.append(delay)

    bot.slots._sleep = sleep
    bot.slots.kick()
    bot.slots.kick()
    assert bot.slots._timer is not None
    await bot.slots._timer
    assert bot.slots._task is not None
    await bot.slots._task
    assert len(waits) == 1 and (await bot.offsets())["ru3"] == (90, "env")


async def test_the_stop_ends_a_look(bot: Slots) -> None:
    started = asyncio.Event()

    async def forever() -> str | None:
        started.set()
        await asyncio.Event().wait()
        return None

    bot.slots.busy = forever
    bot.slots.kick()
    await bot.slots.observe((), {})
    await started.wait()
    task, timer = bot.slots._task, bot.slots._timer
    await bot.slots.shutdown()
    assert task is not None and task.cancelled() and timer is not None and timer.cancelled()


def test_the_bot_runs_it() -> None:
    root = Path(__file__).resolve().parents[1]
    app, main = (root / "bot/app.py").read_text(encoding="utf-8"), (root / "main.py").read_text(encoding="utf-8")
    for line in ("RelayRebootSlots(relay_service, store=db, busy=failover_start.busy)",
                 "pass_listeners.append(relay_reboot_slots.observe)", "relay_reboot_slots.notify = _failover_notify",
                 "relay_reboot_slots=relay_reboot_slots,"):
        assert app.count(line) == 1, line
    assert "services.relay_reboot_slots.kick()" in main and '"relay_reboot_slots")' in main
    assert timedelta(hours=1) == RelayRebootSlots.__init__.__globals__["QUIET_BEFORE"]
