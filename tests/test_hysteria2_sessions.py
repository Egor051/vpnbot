"""The open sessions of Hysteria2 that outlive their key (services/hysteria_sessions.py). The core is
access_world.HysteriaCore: one kick ends one session, at its next traffic."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from access_world import ADMIN, ANN, BOB, MB, HysteriaCore, World

from adapters.id_generator import IdGenerator
from models.dto import VpnKey
from models.enums import QuotaPeriod
from services import hysteria_sessions
from services.hysteria_sessions import META_REPLACED, HysteriaSessions, hysteria_sessions_loop


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path)
    yield world
    await world.db.close()


def _sessions(world: World) -> HysteriaSessions:
    assert world.hysteria.sessions is not None
    return world.hysteria.sessions


def _after_a_restart(world: World) -> HysteriaSessions:
    """The sessions as the bot sees them after it was started anew: the core has run on."""
    return HysteriaSessions(stats=world.core, vpn_keys=world.vpn_keys, store=world.db)  # type: ignore[arg-type]


async def _online(world: World, sessions: int, owner: int = ANN) -> tuple[VpnKey, str]:
    """A new key of *owner* with so many open sessions, and its label."""
    key = await world.hy2_key(owner)
    label = str(key.email_label)
    world.core.sessions[label] = sessions
    return key, label


# ── a key that is gone ────────────────────────────────────────────────────────

async def _revoke(world: World, key: VpnKey) -> None:
    await world.hysteria.revoke(key.owner_user_id, key.id)


async def _delete(world: World, key: VpnKey) -> None:
    await world.hysteria.delete_hysteria2_key(key.owner_user_id, key.id)


async def _block(world: World, key: VpnKey) -> None:
    await world.users.block_user(ADMIN, key.owner_user_id)


async def _too_many_devices(world: World, key: VpnKey) -> None:
    await world.hysteria.revoke_hysteria2_key_system(key.id, action="hysteria2_key_auto_revoked")


async def _term_ends(world: World, key: VpnKey) -> None:
    await world.vpn_keys.set_expiry([key.id], world.clock.shift(hours=1), world.clock.now())
    world.clock.shift(hours=1)
    await world.expiry_job(keep_days=0).revoke_expired_keys()


TakeAway = Callable[[World, VpnKey], Awaitable[None]]
GOES = [_revoke, _delete, _block, _too_many_devices, _term_ends]


@pytest.mark.parametrize("devices", [1, 2, 3])
@pytest.mark.parametrize("goes", GOES, ids=lambda goes: goes.__name__.strip("_"))
async def test_every_session_of_a_key_that_is_gone_ends(world: World, goes: TakeAway, devices: int) -> None:
    (key, label), (_, other) = await _online(world, devices), await _online(world, 2, BOB)
    await goes(world, key)
    assert not await world.works(key)
    for left in range(devices, 0, -1):
        assert await _sessions(world).look(), "they are ending: the next look is soon"
        assert world.core.move(label) is False and world.core.sessions[label] == left - 1
    assert not await _sessions(world).look()
    assert world.core.kicked == [[label]] * devices and not world.core.kicks, "no kick too many, none left"
    assert world.core.move(other, down=1), "nobody else's"


async def test_the_next_key_is_not_touched(world: World) -> None:
    key, label = await _online(world, 2)
    await _delete(world, key)
    await _sessions(world).look()
    _, fresh = await _online(world, 2)
    for _ in range(3):
        world.core.move(label)
        assert world.core.move(fresh, down=1)
        await _sessions(world).look()
    assert world.core.sessions == {label: 0, fresh: 2} and world.core.kicked == [[label]] * 2


async def test_a_key_nobody_uses_is_not_kicked(world: World) -> None:
    key, label = await _online(world, 0)
    await _revoke(world, key)
    assert not await _sessions(world).look()
    # A handshake that was let in just before the revoke comes online a moment later.
    world.core.sessions[label] = 1
    assert await _sessions(world).look() and world.core.kicked == [[label]]


async def test_a_count_that_cannot_be_read_is_nobody(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    key, label = await _online(world, 0)
    await _revoke(world, key)

    async def query_online() -> dict[str, int]:
        return {label: 0}  # what the adapter makes of it

    monkeypatch.setattr(world.core, "query_online", query_online)
    assert not await _sessions(world).look() and not world.core.kicks


async def test_a_session_that_moves_nothing_is_looked_at_once_a_minute(world: World) -> None:
    key, label = await _online(world, 2)
    await _revoke(world, key)
    assert [await _sessions(world).look() for _ in range(3)] == [True, False, False]
    assert world.core.move(label) is False and not world.core.kicks, "so many kicks were one"
    assert [await _sessions(world).look() for _ in range(2)] == [True, False]
    assert world.core.move(label) is False
    assert not await _sessions(world).look() and not world.core.kicks


async def test_a_restart_of_the_bot_loses_no_session(world: World) -> None:
    (deleted, first), (revoked, second), (_, standing) = [await _online(world, 2, owner) for owner in (ANN, ANN, BOB)]
    await _delete(world, deleted)
    await _revoke(world, revoked)
    restarted = _after_a_restart(world)
    for _ in range(2):
        assert await restarted.look()
        assert world.core.move(first) is world.core.move(second) is False
    assert not await restarted.look() and world.core.sessions == {first: 0, second: 0, standing: 2}


async def test_only_what_came_in_with_a_key_of_the_bot_is_ended(world: World) -> None:
    """A paused key is AccessStateService's; with `auth.type: password` the core calls everybody «user»."""
    _, label = await _online(world, 1)
    await world.access.pause_user(ADMIN, ANN)
    world.core.kicked.clear()
    world.core.sessions |= {"user": 3, "hy2_unknown": 1}
    await _sessions(world).look()
    assert world.core.kicked == [["hy2_unknown"]] and world.core.sessions[label] == 1
    assert IdGenerator().hysteria2_label().startswith(hysteria_sessions._LABEL_PREFIX)


# ── an API that does not answer ───────────────────────────────────────────────

@pytest.mark.parametrize("goes", GOES, ids=lambda goes: goes.__name__.strip("_"))
async def test_an_api_that_is_down_is_caught_up_with(
    world: World, goes: TakeAway, caplog: pytest.LogCaptureFixture,
) -> None:
    key, label = await _online(world, 2)
    world.core.down = True
    await goes(world, key)
    assert not await world.works(key)
    with caplog.at_level(logging.INFO, logger="services.hysteria_sessions"):
        assert [await _sessions(world).try_look() for _ in range(3)] == [False] * 3
        assert [record.levelname for record in caplog.records] == ["WARNING"], "not one a minute"
        world.core.down = False
        for _ in range(2):
            assert await _sessions(world).try_look() and world.core.move(label) is False
        assert not await _sessions(world).try_look()
    assert [record.levelname for record in caplog.records] == ["WARNING", "INFO"]
    assert world.core.sessions[label] == 0 and not world.core.kicks


async def test_nobody_waits_for_an_answer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The traffic of the owner is counted against a quota, and neither that nor a pause under way holds a
    revoke back."""
    await world.access.set_quota(ADMIN, ANN, 100 * MB, QuotaPeriod.NEVER)
    keys = [(await _online(world, 2))[0] for _ in range(4)]
    await _online(world, 1, BOB)
    asked: list[str] = []

    def silent(call: str) -> Callable[..., Awaitable[None]]:
        async def ask(*_: object) -> None:
            asked.append(call)
            await asyncio.Event().wait()
        return ask

    for call in ("query_all", "query_online", "kick"):
        monkeypatch.setattr(world.core, call, silent(call))
    waiting = [asyncio.create_task(coro) for coro in (
        world.access.pause_user(ADMIN, BOB), _sessions(world).look(), world.polls.refresh_all_hysteria())]
    while len(asked) < len(waiting):
        await asyncio.sleep(0)
    async with asyncio.timeout(10):
        await _revoke(world, keys[0])
        await _delete(world, keys[1])
        await world.hysteria.rotate_secret(keys[2].id)
        await _block(world, keys[3])
    assert [await world.works(key) for key in keys] == [False] * 4 and len(asked) == len(waiting)
    for task in waiting:
        task.cancel()
    await asyncio.gather(*waiting, return_exceptions=True)


# ── a key with another secret ─────────────────────────────────────────────────

@pytest.mark.parametrize("devices", [1, 2, 3])
async def test_another_secret_ends_the_sessions_that_were_online(world: World, devices: int) -> None:
    key, label = await _online(world, devices)
    await world.hysteria.rotate_secret(key.id)
    for left in range(devices - 1, -1, -1):
        assert await _sessions(world).look()
        assert world.core.move(label) is False
        assert left == 0 or world.core.move(label, down=1), "the others go on until the next kick"
    # The owner has got the new link: its sessions have the same label.
    world.core.sessions[label] += 2
    for _ in range(3):
        assert world.core.move(label, down=1)
        assert not await _sessions(world).look()
    assert world.core.sessions[label] == 2 and world.core.kicked == [[label]] * devices


async def test_an_old_session_that_moves_nothing_is_waited_for(world: World) -> None:
    """So many kicks that nobody has taken are one: what counts is the sessions that ended."""
    key, label = await _online(world, 2)
    await world.hysteria.rotate_secret(key.id)
    assert [await _sessions(world).look() for _ in range(5)] == [True] + [False] * 4
    assert world.core.move(label) is False
    world.core.sessions[label] += 1  # the owner is back with the new link, and one old session is there
    assert world.core.move(label, down=1)
    assert [await _sessions(world).look() for _ in range(3)] == [True, False, False]
    assert world.core.move(label) is False and world.core.move(label, down=1)
    assert not await _sessions(world).look() and not world.core.kicks and world.core.sessions[label] == 1


async def test_an_old_session_that_leaves_by_itself_needs_no_kick(world: World) -> None:
    key, label = await _online(world, 3)
    await world.hysteria.rotate_secret(key.id)
    await _sessions(world).look()
    assert world.core.move(label) is False
    world.core.sessions[label] = 0
    assert not await _sessions(world).look()
    world.core.sessions[label] = 3
    assert not await _sessions(world).look() and world.core.kicked == [[label]]


async def test_the_sessions_are_counted_when_the_api_answers(world: World) -> None:
    (key, label), (idle, unused) = await _online(world, 2), await _online(world, 0)
    world.core.down = True
    await world.hysteria.rotate_secret(key.id)
    await world.hysteria.rotate_secret(idle.id)
    assert not await _sessions(world).try_look()
    world.core.down = False
    assert await _sessions(world).try_look()
    world.core.sessions[unused] = 1
    assert world.core.move(label) is False and world.core.move(label, down=1)
    assert await _sessions(world).try_look() and world.core.move(label) is False
    assert not await _sessions(world).try_look() and world.core.move(unused, down=1)
    assert world.core.kicked == [[label]] * 2


async def test_a_restart_of_the_bot_keeps_the_count(world: World) -> None:
    """A run of «Компрометация» that changes REALITY too restarts the bot a few seconds after the change."""
    (key, label), (late, other) = await _online(world, 3), await _online(world, 1)
    await world.hysteria.rotate_secret(key.id)
    await _sessions(world).look()
    await world.hysteria.rotate_secret(late.id)  # nobody has looked at this one before the restart
    assert world.core.move(label) is False
    assert await _after_a_restart(world).look()
    assert world.core.move(label) is world.core.move(other) is False
    assert await _after_a_restart(world).look() and world.core.move(label) is False
    world.core.sessions |= {label: 2, other: 2}  # with the new link
    for _ in range(2):
        assert world.core.move(label, down=1) and world.core.move(other, down=1)
        assert not await _after_a_restart(world).look()
    assert world.core.kicked == [[label], sorted([label, other]), [label]] and not await world.db.get_meta(META_REPLACED)


async def test_a_secret_that_is_replaced_while_the_count_is_read(world: World) -> None:
    """The first look of a bot that has just started, and an admin at the same moment."""
    reads, slow = 0, asyncio.Event()

    async def get_meta(key: str) -> str | None:
        nonlocal reads
        reads += 1
        stored = await world.db.get_meta(key)
        if reads == 1:
            await slow.wait()
        return stored

    sessions = world.hysteria.sessions = _after_a_restart(world)
    sessions.store = SimpleNamespace(get_meta=get_meta, set_meta=world.db.set_meta)
    key, label = await _online(world, 1)
    first = asyncio.create_task(sessions.look())
    while not reads:
        await asyncio.sleep(0)
    await world.hysteria.rotate_secret(key.id)
    slow.set()
    assert await first and world.core.kicked == [[label]] and reads == 2


@pytest.mark.parametrize("stored", ["{", "[]", '{"hy2_a": 1}', '{"hy2_a": [1, 2, 3, 4]}'])
async def test_a_damaged_count_is_forgotten(world: World, stored: str) -> None:
    await world.db.set_meta(META_REPLACED, stored)
    key, label = await _online(world, 1)
    await _revoke(world, key)
    assert await _sessions(world).look() and world.core.kicked == [[label]]
    assert not await world.db.get_meta(META_REPLACED)


async def test_a_restarted_core_has_no_old_session_left(world: World) -> None:
    key, label = await _online(world, 2)
    world.core.move(label, down=MB)
    await world.hysteria.rotate_secret(key.id)
    await _sessions(world).look()
    world.core.kicks.clear()
    world.core.sessions, world.core.counters = {label: 2}, {label: (0, 1)}
    assert not await _sessions(world).look() and not world.core.kicks


async def test_a_key_that_goes_after_its_secret_loses_every_session(world: World) -> None:
    key, label = await _online(world, 1)
    await world.hysteria.rotate_secret(key.id)
    await _sessions(world).look()
    assert world.core.move(label) is False
    world.core.sessions[label] = 2
    await _revoke(world, key)
    for _ in range(2):
        assert await _sessions(world).look() and world.core.move(label) is False
    assert not await _sessions(world).look() and not world.core.kicks and not _sessions(world)._replaced


async def test_a_secret_that_is_replaced_twice_is_counted_anew(world: World) -> None:
    key, label = await _online(world, 1)
    await world.hysteria.rotate_secret(key.id)
    await _sessions(world).look()
    world.core.sessions[label] = 3
    await world.hysteria.rotate_secret(key.id)
    for _ in range(3):
        assert await _sessions(world).look()
        assert world.core.move(label) is False
        world.core.move(label, down=1)
    assert not await _sessions(world).look() and world.core.sessions[label] == 0


async def test_a_secret_that_is_replaced_during_a_look_is_counted_anew(
    world: World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    key, label = await _online(world, 1)
    await world.hysteria.rotate_secret(key.id)
    await _sessions(world).look()
    assert world.core.move(label) is False, "nobody is left with the first secret"
    asked, answers, query_online = asyncio.Event(), asyncio.Event(), world.core.query_online

    async def slow() -> dict[str, int]:
        online = await query_online()
        asked.set()
        await answers.wait()
        return online

    monkeypatch.setattr(world.core, "query_online", slow)
    under_way = asyncio.create_task(_sessions(world).look())
    await asked.wait()
    world.core.sessions[label] = 2  # with the second one, which is replaced now
    await world.hysteria.rotate_secret(key.id)
    answers.set()
    assert not await under_way
    for _ in range(2):
        assert await _sessions(world).look() and world.core.move(label) is False
    assert not await _sessions(world).look() and world.core.sessions[label] == 0


async def test_the_list_of_replaced_secrets_has_its_bounds(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr(hysteria_sessions, "time", lambda: now)
    monkeypatch.setattr(hysteria_sessions, "_REPLACED_KEYS", 2)
    labels = []
    for _ in range(3):
        key, label = await _online(world, 1)
        labels.append(label)
        await world.hysteria.rotate_secret(key.id)
    await world.hysteria.rotate_secret(key.id)
    assert list(_sessions(world)._replaced) == labels[1:], "the latest ones"
    now = 24 * 3600 - 1
    await _sessions(world).look()
    assert world.core.kicked == [labels[1:]] and list(_sessions(world)._replaced) == labels[1:]
    now += 1
    await _sessions(world).look()
    assert len(world.core.kicked) == 1 and not _sessions(world)._replaced, "a day is enough"
    assert not await world.db.get_meta(META_REPLACED)


# ── the loop ──────────────────────────────────────────────────────────────────

class _Script(HysteriaSessions):
    """Answers the looks of the loop by *script*; an exception is raised."""

    def __init__(self, *script: bool | Exception) -> None:
        super().__init__(stats=HysteriaCore(), vpn_keys=SimpleNamespace(), store=SimpleNamespace())  # type: ignore[arg-type]
        self.script = list(script)
        self.looked = asyncio.Event()

    async def look(self) -> bool:
        answer = self.script.pop(0)
        if not self.script:
            self.looked.set()
        if isinstance(answer, Exception):
            raise answer
        return answer


async def _until(looked: asyncio.Event) -> None:
    async with asyncio.timeout(10):
        await looked.wait()


async def _another_secret(world: World, key: VpnKey) -> None:
    await world.hysteria.rotate_secret(key.id)


@pytest.mark.parametrize("goes", [*GOES, _another_secret], ids=lambda goes: goes.__name__.strip("_"))
async def test_the_loop_looks_when_a_key_goes_and_not_before(
    world: World, monkeypatch: pytest.MonkeyPatch, goes: TakeAway,
) -> None:
    key, label = await _online(world, 1)
    sessions, waits = _sessions(world), asyncio.Queue[None]()
    wait_for_change = sessions.wait_for_change

    async def wait(seconds: float) -> None:
        waits.put_nowait(None)
        await wait_for_change(seconds)

    monkeypatch.setattr(sessions, "wait_for_change", wait)
    task = asyncio.create_task(hysteria_sessions_loop(sessions, interval=3600, soon=0))
    try:
        async with asyncio.timeout(10):
            await waits.get()
            assert not world.core.kicked
            await goes(world, key)
            await waits.get()
        assert set(map(tuple, world.core.kicked)) == {(label,)} and world.core.move(label) is False
        await asyncio.sleep(0.02)
        assert waits.empty(), "nothing has changed"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_loop_looks_again_while_sessions_end_and_outlives_a_failure(caplog: pytest.LogCaptureFixture) -> None:
    sessions = _Script(True, True, False)
    task = asyncio.create_task(hysteria_sessions_loop(sessions, interval=3600, soon=0))
    await _until(sessions.looked)
    failing = _Script(RuntimeError("database is locked"), False)
    second = asyncio.create_task(hysteria_sessions_loop(failing, interval=0, soon=0))
    try:
        with caplog.at_level(logging.WARNING, logger="services.hysteria_sessions"):
            await _until(failing.looked)
        assert "database is locked" in caplog.text and not second.done()
        await asyncio.sleep(0.02)
        assert not task.done(), "an hour until the next look"
    finally:
        for one in (task, second):
            one.cancel()
        await asyncio.gather(task, second, return_exceptions=True)


async def test_the_loop_leaves_a_removed_protocol_alone(world: World) -> None:
    key, _ = await _online(world, 1)
    asked: list[str] = []

    def is_uninstalled(name: str) -> bool:
        asked.append(name)
        return True

    registry: Any = SimpleNamespace(is_uninstalled=is_uninstalled)
    await _delete(world, key)
    task = asyncio.create_task(hysteria_sessions_loop(_sessions(world), registry, interval=3600, soon=0))
    for _ in range(20):
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert set(asked) == {"hysteria2"} and len(asked) <= 2 and not world.core.kicked


def test_main_runs_the_loop() -> None:
    main = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")
    assert "hysteria_sessions_loop(services.hysteria.sessions, uninstalled)" in main
    assert "hysteria_sessions_task.cancel()" in main
