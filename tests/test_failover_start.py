"""«🛡 Отказоустойчивость» switches itself on (services/failover_start.py, docs/failover.md «It
switches itself on»): as soon as there is something to switch on, one half after the other, never
against «⏹ Выключить» — and by switching on it moves neither a name nor a relay's traffic. The
world is tests/relay_world.py: the real services over relays that answer as the real agent does.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from failover_sky import Sky
from relay_world import HE2, HE3, RU1, RU2, SUB_PORT, Roles, roles_world
from test_fallback_mode import MAIN, ORIGIN, RELAY_NAME, TOKEN, ZONE
from test_relay import ADMIN

from adapters.clock import ClockProvider
from bot.handlers.admin_relays import DEPLOY_OP_KIND
from i18n import t
from models.enums import AuditEntityType
from models.failover_settings import FailoverSettings
from repositories.audit_log import AuditLogRepository
from repositories.failover import META_DOMAIN_JOURNAL, META_RELAY_FAILOVER, META_SUB_BACKUP_HOST, META_SWITCHING
from services.audit import AuditService
from services.errors import InvalidOperation
from services.failover_start import META_START, RELAY_OPS, SETTLE_SECONDS, FailoverStart, moves
from services.packages import TRACK_KIND
from services.relay_drill import OP_KIND
from services.relay_failover import SYNC_BACKOFF_SECONDS
from services.tracked_ops import TrackedOp, TrackedOps

pytestmark = pytest.mark.timeout(60)
ON, OFF = "relay_failover_enabled", "relay_failover_disabled"


class Bot:
    """The part of the bot that switches the failover on, wired as bot/app.py wires it. Time stands
    still: a wait ends when a test says so."""

    def __init__(self, world: Roles) -> None:
        self.world = world
        self.said: list[tuple[str, list[str]]] = []
        self.asked: list[tuple[str, list[str]]] = []
        self.offline = False
        self.run: Any = None
        self.drills = SimpleNamespace(running=False)
        self.ops = TrackedOps(world.db)
        world.audit.rows.clear()
        self.boot()

    def boot(self) -> None:
        """The bot starts: nothing in memory, everything in the database."""
        self.waits: list[tuple[float, asyncio.Future[None]]] = []
        world = self.world
        self.start = FailoverStart(
            world.failover, notify=self._take(self.said), ask=self._take(self.asked), runs=self, ops=self.ops,  # type: ignore[arg-type]
            drills=self.drills, monotonic=lambda: world.mono[0], sleep=self._sleep,
        )
        world.relay_service.catalog_listeners[:] = [world.failover.refresh, self.start.changed]
        for listeners in (world.dns_service.listeners, world.service.listeners, world.failover.listeners):
            listeners[:] = [self.start.kick]
        self.start.kick()

    def _take(self, where: list[tuple[str, list[str]]]) -> Callable[[str, Any], Any]:
        async def take(text: str, markup: Any) -> None:
            if self.offline:
                raise RuntimeError("Telegram: Bad Gateway")
            where.append((text, [b.callback_data for row in markup.inline_keyboard for b in row]))
        return take

    async def active(self) -> Any:
        """The wizard's run."""
        return self.run

    async def _sleep(self, delay: float) -> None:
        done = asyncio.get_running_loop().create_future()
        self.waits.append((delay, done))
        await done

    @property
    def pending(self) -> list[float]:
        return [delay for delay, done in self.waits if not done.done()]

    async def look(self) -> None:
        """A pass of the health loop, and everything it starts."""
        await self.start.observe((), {})
        await self.settle()

    async def settle(self) -> None:
        for _ in range(20):
            for task in (self.start._task, self.world.failover._sync_task):
                if task is not None and not task.done():
                    await asyncio.wait({task})
            await asyncio.sleep(0)

    async def quiet(self) -> None:
        """The wait that is running is over."""
        await asyncio.sleep(0)
        for _, done in self.waits:
            if not done.done():
                done.set_result(None)
        await self.settle()

    def take(self) -> list[str]:
        found = [text for text, _ in self.said]
        self.said.clear()
        return found

    @property
    def config(self) -> FailoverSettings:
        return self.world.failover.config

    @property
    def on(self) -> tuple[bool, bool]:
        return self.config.enabled, self.config.dns

    def still(self) -> bool:
        """No name was written, no relay's traffic goes anywhere else than to main."""
        written = [c for c in self.world.cf.calls if c[0] in ("POST", "PATCH", "DELETE")]
        moved = [ip for ip, sim in self.world.sim.hosts.items()
                 if sim.live != MAIN or (sim.failover.get("state") or {}).get("last_switch") is not None]
        return not written and not moved

    async def names(self, *names: str) -> None:
        """The DNS half: the origin and the names."""
        await self.world.service.prepare_origin(ADMIN, ORIGIN)
        for name in names or (ZONE, RELAY_NAME):
            if not self.world.cf.a(name):
                self.world.cf.add(name, MAIN)
            await self.world.service.add_name(ADMIN, name)
        self.world.cf.calls.clear()


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    world = await roles_world(tmp_path)
    yield world
    await world.close()


@pytest.fixture
async def bot(world: Roles) -> Any:
    bot = Bot(world)
    yield bot
    await bot.start.shutdown()


async def _needs(bot: Bot) -> list[str]:
    return [need.key for need in await bot.start.needs()]


# ── from nothing to everything ────────────────────────────────────────────────


async def test_a_bare_server_waits_and_says_nothing(bot: Bot) -> None:
    await bot.quiet()
    await bot.look()
    assert bot.on == (False, False) and bot.said == bot.asked == [] and bot.world.audit.rows == []
    [need] = await bot.start.needs()
    assert need.key == "ft_need_external" and need.button == ("btn_relay_add", "admin:relay:add")


async def test_the_relays_come_later_and_the_token_last(bot: Bot) -> None:
    """Off → one half → both, without a button; each time one message, and nothing moves."""
    world = bot.world
    world.token_file.delete()
    await world.add("he2", HE2, "external")
    await bot.look()
    assert bot.on == (False, False) and bot.said == [] and await _needs(bot) == ["ft_need_internal"]

    await world.add("ru1", RU1, "internal")
    await bot.quiet()
    assert bot.on == (True, False) and world.sim.hosts[RU1].failover["enabled"] is True and bot.still()
    [text] = bot.take()
    assert text.startswith(t("ft_auto_half")) and t("ft_auto_still") in text and "ru1" in text and "he2" in text
    assert t("ft_need_token") in text and t("ft_need_origin") in text, "what is not ready, and why"
    [row] = [r for r in world.audit.rows if r["action"] == ON]
    assert row["actor_user_id"] is None, "by the bot itself"
    assert await _needs(bot) == ["ft_need_token", "ft_need_origin"]
    assert {n.button for n in await bot.start.needs()} == {("btn_fb_setup", "admin:ft:setup")}

    await bot.look()
    assert bot.said == [], "nothing new"
    world.token_file.save(TOKEN)
    await bot.names()
    await bot.quiet()
    assert bot.on == (True, True) and bot.still()
    [text] = bot.take()
    assert text.startswith(t("ft_auto_on")) and t("ft_when_rest") not in text and await _needs(bot) == []
    calls = len(world.sim.calls)
    for _ in range(3):
        await bot.look()
    assert bot.said == [] and len(world.sim.calls) == calls, "on: no relay is asked for anything any more"


async def test_a_token_stored_in_the_panel_is_what_it_waited_for(bot: Bot) -> None:
    """The token of any screen (services/dns.py), checked and stored: a look follows by itself."""
    world = bot.world
    await world.add("he2", HE2, "external")
    await bot.names()
    world.token_file.delete()
    await bot.quiet()
    assert bot.on == (False, False)
    await world.dns_service.set_token(ADMIN, TOKEN, [ZONE])
    world.cf.calls.clear()
    await bot.quiet()
    assert bot.on == (True, True) and bot.still()


async def test_the_names_first_and_the_relay_in_russia_later(bot: Bot) -> None:
    world = bot.world
    await bot.names()
    await world.add("he2", HE2, "external")
    await bot.quiet()
    assert bot.on == (True, True) and bot.still()
    [text] = bot.take()
    assert text.startswith(t("ft_auto_on")) and t("ft_need_russia") in text and t("ft_auto_backup_none") in text
    await world.add("ru1", RU1, "internal")
    await bot.quiet()
    [text] = bot.take()
    assert t("ft_auto_relays", names="ru1", spares="he2") in text and world.sim.hosts[RU1].failover["enabled"] is True
    assert t("ft_auto_backup_offer", host=f"<code>ru1.{ZONE}</code>") in text, "offered with the relay that can serve it"
    assert bot.still()


async def test_a_token_deleted_for_a_while_does_not_take_the_names_back(bot: Bot) -> None:
    """On, the token gone, a relay in Russia added meanwhile: that half is set up, the other one is
    still wanted and works again with the next token."""
    world = bot.world
    await bot.names()
    await world.add("he2", HE2, "external")
    await bot.quiet()
    world.token_file.delete()
    await world.add("ru1", RU1, "internal")
    await bot.quiet()
    assert bot.on == (True, True) and world.sim.hosts[RU1].failover["enabled"] is True
    assert t("ft_need_token") in bot.take()[-1]


async def test_a_half_that_was_on_before_this_bot_is_finished(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    await world.repo.set_setting(META_RELAY_FAILOVER, json.dumps({"enabled": True, "dns": False}))
    await world.failover.refresh()
    await world.service.prepare_origin(ADMIN, ORIGIN)
    world.cf.add(ZONE, MAIN)
    await world.service.add_name(ADMIN, ZONE)
    bot = Bot(world)
    world.cf.calls.clear()
    await bot.quiet()
    assert bot.on == (True, True) and bot.still() and bot.take()[0].startswith(t("ft_auto_on"))
    await bot.start.shutdown()


async def test_what_the_admin_switched_on_is_no_news(bot: Bot) -> None:
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    await bot.names()
    await bot.world.failover.enable(ADMIN)
    await bot.quiet()
    await bot.look()
    assert bot.on == (True, True) and bot.said == []


async def test_a_change_waits_until_it_is_quiet(bot: Bot) -> None:
    """A relay is added in steps: the look comes once, a while after the last of them."""
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    await asyncio.sleep(0)
    assert bot.pending == [SETTLE_SECONDS] and bot.on == (False, False)
    await bot.quiet()
    assert bot.on == (True, False)


async def test_proxies_thresholds_and_order_are_not_touched(bot: Bot) -> None:
    he2, he3 = await bot.world.add("he2", HE2, "external"), await bot.world.add("he3", HE3, "external")
    await bot.world.failover.set_number(ADMIN, "fails", 5)
    await bot.world.failover.move_up(ADMIN, he3.id)
    await bot.world.add("ru1", RU1, "internal")
    before = bot.config
    await bot.quiet()
    after = bot.config
    assert after.enabled and not after.proxy and after.order == (he3.id, he2.id)
    for key in ("fails", "window", "interval", "back"):
        assert getattr(after, key) == getattr(before, key), key


# ── «⏹ Выключить» is a decision ───────────────────────────────────────────────


async def test_off_by_hand_stays_off_over_a_restart_until_the_admin_says_so(bot: Bot) -> None:
    world = bot.world
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    await bot.quiet()
    await world.failover.disable(ADMIN)
    bot.take()
    await bot.start.shutdown()
    bot.boot()
    await bot.quiet()
    # Not after a change either, and a relay without a place is no question any more.
    await world.add("ru2", RU2, None)
    await bot.names()
    await bot.quiet()
    assert bot.on == (False, False) and bot.config.off is True and bot.said == bot.asked == []
    await world.failover.enable(ADMIN)
    assert bot.on == (True, True) and bot.config.off is False


async def test_the_button_with_nothing_to_switch_on_yet_lifts_the_decision(bot: Bot) -> None:
    world = bot.world
    await world.failover.disable(ADMIN)
    await world.failover.allow(ADMIN)
    assert bot.config.off is False and bot.on == (False, False)
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    await bot.quiet()
    assert bot.on == (True, False)


async def test_off_pressed_while_it_is_being_switched_on_wins(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    world = bot.world
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    plan = world.failover.plan

    async def slow(actor: int | None) -> Any:
        found = await plan(actor)
        if actor is None and not bot.config.off:
            await world.failover.disable(ADMIN)
        return found

    monkeypatch.setattr(world.failover, "plan", slow)
    await bot.look()
    assert bot.on == (False, False) and bot.config.off is True and bot.said == []
    assert world.sim.hosts[RU1].failover["enabled"] is False
    assert json.loads(await world.repo.get_setting(META_START) or "{}").get("owed") is False


@pytest.mark.parametrize(("history", "enabled"), [
    ([], True), ([ON, OFF], False), ([OFF, ON], True), ([OFF], False), ([OFF, "relay_failover_order"], False),
], ids=["no_history", "off_last", "on_last", "off_only", "something_else_after"])
async def test_a_server_from_before_the_decision_had_a_field(world: Roles, history: list[str], enabled: bool) -> None:
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    bot = Bot(world)
    # What the previous bot stored: no «off».
    await world.repo.set_setting(META_RELAY_FAILOVER, json.dumps({"enabled": False, "dns": False, "fails": 3}))
    for action in history:
        await world.audit.write(actor_user_id=ADMIN, action=action, entity_type=AuditEntityType.SYSTEM, entity_id=None, details={})
    await world.failover.decided()
    # The audit is pruned with time; what it said is kept.
    world.audit.rows.clear()
    await bot.quiet()
    assert bot.config.enabled is enabled and bot.config.off is (not enabled)
    await bot.start.shutdown()


async def test_the_audit_remembers_the_last_decision(world: Roles) -> None:
    """The same question to the real table."""
    audit = AuditService(AuditLogRepository(world.db), ClockProvider())
    assert await audit.last_of((ON, OFF)) is None
    for action in (OFF, ON, "relay_failover_order"):
        await audit.write(actor_user_id=None, action=action, entity_type=AuditEntityType.SYSTEM, entity_id=None, details={})
    assert await audit.last_of((ON, OFF)) == ON
    assert await audit.last_of((OFF,)) == OFF


async def test_a_downgrade_and_back_keeps_the_decision(world: Roles) -> None:
    """The previous bot reads what this one stored, and writes it back without the new fields."""
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    bot = Bot(world)
    await world.failover.disable(ADMIN)
    stored = json.loads(await world.repo.get_setting(META_RELAY_FAILOVER) or "{}")
    assert stored.pop("off") is True
    await world.repo.set_setting(META_RELAY_FAILOVER, json.dumps(stored))
    await world.failover.refresh()
    bot.boot()
    await bot.quiet()
    assert bot.on == (False, False) and bot.config.off is True
    await bot.start.shutdown()


@pytest.mark.parametrize("raw", ['{"enabled": false, "off": "yes"}', "not json", "[1]"], ids=["bad_field", "no_json", "a_list"])
async def test_a_damaged_setting_asks_the_audit(world: Roles, raw: str) -> None:
    await world.repo.set_setting(META_RELAY_FAILOVER, raw)
    await world.failover.refresh()
    await world.audit.write(actor_user_id=ADMIN, action=OFF, entity_type=AuditEntityType.SYSTEM, entity_id=None, details={})
    assert (await world.failover.decided()).off is True


async def test_a_damaged_memory_costs_nothing(bot: Bot) -> None:
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    for raw in ("{", "[]", '{"told": [1], "why": 5, "asked": {"a": 1}, "unsent": [1, null, "a", ["b"], [1, true]], "owed": "x"}'):
        await bot.world.repo.set_setting(META_START, raw)
        await bot.look()
    assert bot.on == (True, False) and len(bot.take()) == 1


# ── nothing is switched, nothing is met half-way ──────────────────────────────


async def test_switching_on_moves_nothing_and_the_failover_itself_still_works(bot: Bot) -> None:
    """Main is alive: no name written, no traffic moved, not on the later passes either. Then
    main is cut off: the failover does what it is for, by its own thresholds."""
    world = bot.world
    await bot.names()
    await world.add("he2", HE2, "external", agent="17")
    await world.add("ru1", RU1, "internal", agent="17")
    await bot.quiet()
    assert bot.on == (True, True) and bot.still()
    sky = Sky(world)
    await sky.step(10)
    await bot.look()
    assert bot.still() and sky.take() == []
    sky.cut = True
    await sky.step()
    assert sky.names() == {MAIN}, "not on the first bad pass"
    await sky.step(8)
    assert sky.names() == {HE2} and world.sim.hosts[RU1].live == HE2
    await sky.auto.shutdown()


async def test_a_relay_in_russia_that_goes_through_a_spare_stays_there(bot: Bot) -> None:
    """Chained by hand before: it keeps its way, only the name it is called by changes."""
    world = bot.world
    await bot.names()
    he2 = await world.add("he2", HE2, "external", agent="17")
    ru1 = await world.add("ru1", RU1, "internal", agent="17")
    await world.relay_service.change_forward(ADMIN, ru1.id, target_host=he2.host, tcp="443", udp="443")
    await world.status(ru1.id)
    assert world.sim.hosts[RU1].live == HE2
    await bot.quiet()
    assert bot.on == (True, True) and world.sim.hosts[RU1].live == HE2


async def test_an_external_relay_that_forwards_elsewhere_is_not_moved(bot: Bot) -> None:
    world = bot.world
    await bot.names()
    he2 = await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    world.addresses["other.example.net"] = "198.51.100.77"
    sim = world.sim.hosts[HE2]
    sim.target = "other.example.net"
    await world.status(he2.id)
    await bot.quiet()
    await bot.look()
    assert bot.on == (False, False) and sim.live == "198.51.100.77"
    [text] = bot.take()
    assert text.startswith(t("ft_auto_refused")) and "198.51.100.77" in text and "he2" in text
    [need] = await bot.start.needs()
    assert need.key == "ft_need_elsewhere" and need.button == ("btn_ft_relay", f"admin:relay:{he2.id}")
    assert [r.id for r in moves(await world.failover.plan(None), MAIN)] == [he2.id]
    # The admin sent it to main.
    sim.target = ZONE
    await world.status(he2.id)
    await bot.look()
    assert bot.on == (True, True) and bot.take()[0].startswith(t("ft_auto_on"))


async def _switching(bot: Bot, on: bool) -> None:
    await bot.world.repo.set_setting(META_SWITCHING, "1" if on else "")


async def _away(bot: Bot, on: bool) -> None:
    if on:
        await bot.names()
        await bot.world.service.enable(ADMIN)
    else:
        await bot.world.service.disable(ADMIN)


async def _drill(bot: Bot, on: bool) -> None:
    bot.drills.running = on


def _op(kind: str) -> Callable[[Bot, bool], Any]:
    async def op(bot: Bot, on: bool) -> None:
        if on:
            await bot.ops.put(TrackedOp(kind=kind, target="1", started_at=int(time.time()), initiator=ADMIN))
        else:
            await bot.ops.drop(kind, "1")
    return op


async def _journal(bot: Bot, on: bool) -> None:
    await bot.world.repo.set_setting(META_DOMAIN_JOURNAL, '{"run": 1}' if on else "")


def _run(mode: str, state: str) -> Callable[[Bot, bool], Any]:
    async def run(bot: Bot, on: bool) -> None:
        bot.run = SimpleNamespace(mode=mode, state=state) if on else None
    return run


async def _relay_busy(bot: Bot, on: bool) -> None:
    (bot.world.relay_service._busy.add if on else bot.world.relay_service._busy.discard)(999)


async def _proxies(bot: Bot, on: bool) -> None:
    bot.world.failover._held = on


async def _held(bot: Bot, on: bool) -> None:
    async def held() -> bool:
        return True
    bot.start.held = [held] if on else []


@pytest.mark.parametrize(("work", "need"), [
    (_switching, "ft_busy_switch"), (_away, "ft_busy_away"), (_drill, "ft_busy_drill"), (_op(OP_KIND), "ft_busy_drill"),
    (_journal, "ft_busy_domain"), (_run("domain", "planned"), "ft_busy_domain"), (_run("ipchange", "running"), "ft_busy_domain"),
    (_run("backup", "running"), "ft_busy_task"), (_op(DEPLOY_OP_KIND), "ft_busy_relay"), (_op(TRACK_KIND), "ft_busy_relay"),
    (_relay_busy, "ft_busy_relay"), (_proxies, "ft_busy_relay"), (_held, "ft_busy_task"),
], ids=["switch", "names_away", "drill", "drill_after_restart", "domain_journal", "domain_plan", "ip_change", "task",
        "relay_deploy", "relay_packages", "relay_told", "proxies", "all_servers"])
async def test_it_waits_while_something_else_is_going_on(bot: Bot, work: Callable[[Bot, bool], Any], need: str) -> None:
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    await work(bot, True)
    calls = len(bot.world.sim.requests(RU1, "failover-set"))
    await bot.look()
    assert not bot.config.enabled and bot.said == [] and len(bot.world.sim.requests(RU1, "failover-set")) == calls
    assert await _needs(bot) == [need] and bot.pending, "and looks again by itself"
    await work(bot, False)
    await bot.quiet()
    assert bot.config.enabled and len(bot.take()) == 1


async def test_a_plan_nobody_confirmed_does_not_hold_it_back(bot: Bot) -> None:
    bot.run = SimpleNamespace(mode="backup", state="planned")
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    await bot.quiet()
    assert bot.on == (True, False)


async def test_a_relay_that_is_being_installed_is_not_asked_about(bot: Bot) -> None:
    """Its place was said before the installation and is written at the end of the pairing."""
    on = True

    async def held() -> bool:
        return on

    bot.start.held = [held]
    await bot.world.add("he2", HE2, None)
    await bot.look()
    assert bot.asked == [] and bot.pending
    on = False
    await bot.quiet()
    assert len(bot.asked) == 1


def test_the_operations_it_waits_for_are_the_real_ones() -> None:
    assert RELAY_OPS == {DEPLOY_OP_KIND, TRACK_KIND}


# ── failures, restarts, Telegram ──────────────────────────────────────────────


async def test_main_is_unreachable_just_then(bot: Bot) -> None:
    """The relay refuses the new forward (nothing answers behind it): said once, tried again after
    the pause and not before, said once more when it works. Its traffic stays where it was."""
    world = bot.world
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    sim = world.sim.hosts[RU1]
    sim.apply_error = "the new forward did not work (TCP connect), rolled back"
    await bot.quiet()
    [text] = bot.take()
    assert text.startswith(t("ft_auto_none")) and "ru1" in text and t("rf_done_partly") in text
    assert t("rf_line_backup_off") in text, "nothing works yet that could serve the second address"
    assert bot.config.enabled and sim.tcp == [443] and bot.still()
    tried = len(world.sim.requests(RU1, "apply"))
    for _ in range(5):
        await bot.look()
        await world.status((await world.relays_repo.list_all())[1].id)
    assert len(world.sim.requests(RU1, "apply")) == tried and bot.said == []
    world.mono[0] += SYNC_BACKOFF_SECONDS + 1
    await bot.look()
    assert len(world.sim.requests(RU1, "apply")) == tried + 1 and bot.said == [], "the same reason is not told again"
    sim.apply_error = ""
    world.mono[0] += SYNC_BACKOFF_SECONDS + 1
    await bot.look()
    [text] = bot.take()
    assert t("ft_auto_relays", names="ru1", spares="he2") in text and SUB_PORT in sim.tcp and sim.failover["enabled"] is True
    assert bot.still()


async def test_without_a_health_loop_it_tries_again_by_its_own_timer(bot: Bot) -> None:
    world = bot.world
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    world.sim.hosts[RU1].apply_error = "rolled back"
    await bot.quiet()
    await bot.settle()
    assert bot.pending, "a timer is running"
    await bot.quiet()  # too early: the relay's own refresh of the catalog asked for a look
    assert bot.pending == [SYNC_BACKOFF_SECONDS]
    world.sim.hosts[RU1].apply_error = ""
    world.mono[0] += SYNC_BACKOFF_SECONDS + 1
    bot.take()
    await bot.quiet()
    assert len(bot.take()) == 1 and world.sim.hosts[RU1].failover["enabled"] is True


async def test_one_relay_that_is_not_ready_does_not_hold_the_others(bot: Bot) -> None:
    world = bot.world
    await bot.names()
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    old = await world.add("ru2", RU2, "internal", agent="13")
    await bot.quiet()
    [text] = bot.take()
    assert bot.on == (True, True) and text.startswith(t("ft_auto_on")) and "ru2" in text and "13" in text
    assert [n.button for n in await bot.start.needs()] == [("btn_ft_relay", f"admin:relay:{old.id}")]


async def test_every_relay_in_russia_has_to_be_updated_first(bot: Bot) -> None:
    await bot.world.add("he2", HE2, "external")
    old = await bot.world.add("ru1", RU1, "internal", agent="13")
    await bot.quiet()
    assert bot.on == (False, False) and bot.said == []
    [need] = await bot.start.needs()
    assert need.key == "ft_need_update" and need.button == ("btn_ft_relay", f"admin:relay:{old.id}") and "13" in need.text


async def test_a_restart_half_way_goes_on_and_is_told_once(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    world = bot.world
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    reached, apply = asyncio.Event(), world.failover._apply

    async def stuck(actor: int | None, relay: Any) -> Any:
        if relay.internal:
            reached.set()
            await asyncio.Event().wait()
        return await apply(actor, relay)

    monkeypatch.setattr(world.failover, "_apply", stuck)
    await bot.start.observe((), {})
    await reached.wait()
    await bot.start.shutdown()
    assert bot.config.enabled and world.sim.hosts[RU1].failover["enabled"] is False and bot.said == []
    monkeypatch.setattr(world.failover, "_apply", apply)
    bot.boot()
    await bot.quiet()
    assert world.sim.hosts[RU1].failover["enabled"] is True and len(bot.take()) == 1 and bot.still()
    await bot.start.shutdown()
    bot.boot()
    await bot.quiet()
    assert bot.said == [], "a restart is no news"


async def test_nobody_received_the_message(bot: Bot) -> None:
    """Sent once Telegram is back, over a restart, and no relay is told anything twice for it."""
    world = bot.world
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    bot.offline = True
    await bot.quiet()
    assert bot.on == (True, False) and bot.said == [] and bot.pending
    calls = len(world.sim.calls)
    await bot.look()
    await bot.start.shutdown()
    bot.boot()
    await bot.quiet()
    bot.offline = False
    await bot.look()
    await bot.look()
    assert len(bot.take()) == 1 and len(world.sim.calls) == calls


async def test_an_error_of_the_look_itself_is_not_the_end(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    plan = bot.world.failover.plan

    async def broken(actor: int | None) -> Any:
        raise RuntimeError("disk I/O error")

    monkeypatch.setattr(bot.world.failover, "plan", broken)
    await bot.look()
    assert SYNC_BACKOFF_SECONDS in bot.pending
    monkeypatch.setattr(bot.world.failover, "plan", plan)
    await bot.look()
    assert not bot.config.enabled, "not before the pause is over"
    bot.world.mono[0] += SYNC_BACKOFF_SECONDS + 1
    await bot.look()
    assert bot.config.enabled


async def test_a_refusal_is_said_once_and_tried_again(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    """The last spare went away between the look and the switch-on."""
    world, enable = bot.world, bot.world.failover.enable
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")

    async def refused(actor: int | None) -> Any:
        raise InvalidOperation("нечего включать", key="rf_err_no_external")

    monkeypatch.setattr(world.failover, "enable", refused)
    for _ in range(3):
        await bot.look()
        world.mono[0] += SYNC_BACKOFF_SECONDS + 1
    [text] = bot.take()
    assert t("rf_err_no_external") in text and bot.on == (False, False)
    monkeypatch.setattr(world.failover, "enable", enable)
    # The run of the wizard that was in the way is over: a look follows by itself.
    await bot.start.wizard_finished(SimpleNamespace(mode="domain"))  # type: ignore[arg-type]
    await bot.quiet()
    assert bot.on == (True, False) and len(bot.take()) == 1


async def test_a_change_during_a_look_is_looked_at_too(bot: Bot, monkeypatch: pytest.MonkeyPatch) -> None:
    entered, go, look = asyncio.Event(), asyncio.Event(), bot.start.look

    async def slow() -> None:
        entered.set()
        await go.wait()

    monkeypatch.setattr(bot.start, "look", slow)
    await bot.start.observe((), {})
    await entered.wait()
    await bot.start.observe((), {})
    monkeypatch.setattr(bot.start, "look", look)
    go.set()
    await bot.settle()
    assert bot.pending == [SETTLE_SECONDS]


# ── where a relay stands ──────────────────────────────────────────────────────


async def test_a_relay_without_a_place_is_asked_about_once(bot: Bot) -> None:
    world = bot.world
    ru1 = await world.add("ru1", RU1, None)
    he2 = await world.add("he2", HE2, None)
    await bot.quiet()
    [(text, buttons)] = bot.asked
    assert "ru1" in text and "RU" in text and "DE" in text, "the country of the address is a hint"
    assert buttons == [f"admin:ft:loc:{r.id}:{place}" for r in (ru1, he2) for place in "ie"]
    assert (await world.get(ru1.id)).location is None, "never guessed"
    assert await _needs(bot) == ["ft_need_place", "ft_need_place"]
    await bot.start.shutdown()
    bot.boot()
    await bot.quiet()
    await bot.look()
    assert len(bot.asked) == 1 and bot.on == (False, False)
    # Another one is another question; the answers are what it takes to begin.
    he3 = await world.add("he3", HE3, None)
    await bot.quiet()
    assert bot.asked[1][1] == [f"admin:ft:loc:{he3.id}:i", f"admin:ft:loc:{he3.id}:e"] and len(bot.asked) == 2
    await world.failover.set_location(ADMIN, ru1.id, "internal")
    await world.failover.set_location(ADMIN, he2.id, "external")
    await bot.quiet()
    assert bot.on == (True, False) and t("ft_need_place", name="he3") in bot.take()[0] and len(bot.asked) == 2


async def test_the_question_waits_for_telegram(bot: Bot) -> None:
    await bot.world.add("ru1", RU1, None)
    await bot.world.add("off", RU2, None, enabled=False)
    bot.offline = True
    await bot.quiet()
    bot.offline = False
    await bot.look()
    await bot.look()
    [(text, _)] = bot.asked
    assert "ru1" in text and "OFF" not in text, "a relay that is off is not asked about"


# ── the subscription's second address ─────────────────────────────────────────


OFFER = ["admin:ft:bk:ok", "admin:ft"]


async def test_the_backup_address_is_offered_and_never_added_by_the_bot(bot: Bot) -> None:
    """Root on the relay can read the subscriptions that go through it: the risk is said first, a
    button adds the address, and neither a pass nor the other half does it instead."""
    world = bot.world
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    await bot.quiet()
    [(text, buttons)] = bot.said
    assert t("ft_auto_backup_offer", host=f"<code>ru1.{ZONE}</code>") in text and t("rf_backup_risk") in text and buttons == OFFER
    assert not bot.config.backup and world.failover.backup_host is None
    bot.said.clear()
    await bot.names()
    await bot.quiet()
    [(text, buttons)] = bot.said
    assert bot.on == (True, True) and buttons == ["admin:ft"] and t("rf_line_backup_off") in text, "offered once"
    assert not bot.config.backup and not await world.repo.get_setting(META_SUB_BACKUP_HOST)


async def test_the_offer_comes_when_both_halves_start_together(bot: Bot) -> None:
    """The usual server: the names were set long ago, so the first start is a whole one."""
    await bot.names()
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    await bot.quiet()
    [(text, buttons)] = bot.said
    assert bot.on == (True, True) and text.startswith(t("ft_auto_on"))
    assert t("ft_auto_backup_offer", host=f"<code>ru1.{ZONE}</code>") in text and buttons == OFFER and not bot.config.backup


async def test_the_offer_comes_with_a_relay_in_russia_after_the_names(bot: Bot) -> None:
    await bot.names()
    await bot.world.add("he2", HE2, "external")
    await bot.quiet()
    [(_, buttons)] = bot.said
    assert bot.on[1] and buttons == ["admin:ft"], "no relay could serve it yet"
    bot.said.clear()
    await bot.world.add("ru1", RU1, "internal")
    await bot.quiet()
    assert [buttons for _, buttons in bot.said] == [OFFER]


async def test_the_offer_says_that_the_certificate_does_not_cover_it(bot: Bot) -> None:
    bot.world.coverage.san = [ZONE]
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    await bot.quiet()
    [(text, buttons)] = bot.said
    assert t("rf_backup_after_reissue", host=f"<code>ru1.{ZONE}</code>") in text and buttons == OFFER


async def test_the_offer_waits_for_telegram_with_its_button(bot: Bot) -> None:
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    bot.offline = True
    await bot.quiet()
    await bot.start.shutdown()
    bot.boot()
    bot.offline = False
    await bot.quiet()
    [(_, buttons)] = bot.said
    assert buttons == OFFER


async def test_an_address_that_is_on_already_stays_and_is_not_offered(world: Roles) -> None:
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal")
    await world.failover.set_backup(ADMIN, True)
    bot = Bot(world)
    await bot.quiet()
    [(text, buttons)] = bot.said
    assert bot.config.backup and buttons == ["admin:ft"] and t("rf_line_backup_on", host=f"<code>ru1.{ZONE}</code>") in text
    await bot.start.shutdown()


@pytest.mark.parametrize(("settings", "said"), [({}, True), ({"subscription_public_port": 0}, False)], ids=["no_name", "no_subscription"])
async def test_without_anything_to_offer(tmp_path: Path, settings: dict[str, Any], said: bool) -> None:
    world = await roles_world(tmp_path, **settings)
    await world.add("he2", HE2, "external")
    await world.add("ru1", RU1, "internal", host=RU1)
    bot = Bot(world)
    await bot.quiet()
    [(text, buttons)] = bot.said
    assert bot.on == (True, False) and buttons == ["admin:ft"] and (t("ft_auto_backup_none") in text) is said
    await bot.start.shutdown()
    await world.close()


async def test_the_admins_own_button_still_adds_it_after_its_plan(bot: Bot) -> None:
    await bot.world.add("he2", HE2, "external")
    await bot.world.add("ru1", RU1, "internal")
    await bot.world.failover.enable(ADMIN)
    assert bot.config.backup and bot.world.failover.backup_host == f"ru1.{ZONE}"


# ── the wiring ────────────────────────────────────────────────────────────────


def test_the_bot_asks_it_after_every_change() -> None:
    """bot/app.py and main.py: every place a change comes from, the pass — last — and the stop."""
    root = Path(__file__).resolve().parents[1]
    app, main = (root / "bot/app.py").read_text(encoding="utf-8"), (root / "main.py").read_text(encoding="utf-8")
    for line in (
        "relay_service.catalog_listeners.append(failover_start.changed)",
        "for changes in (dns_service.listeners, fallback_service.listeners, relay_failover_service.listeners):",
        "wizard_service.add_finish_listener(failover_start.wizard_finished)", "failover_start.ops = tracked_ops",
        "failover_start.runs = wizard_service", "failover_start.notify = _failover_notify", "failover_start.ask = _relay_place_card",
        "await relay_failover_service.decided()",
    ):
        assert app.count(line) == 1, line
    listeners = [line for line in app.splitlines() if "pass_listeners.append(" in line]
    assert "failover_start.observe" in listeners[-1]
    assert "services.failover_start.kick()" in main and '("failover_start", "relay_failover"' in main
