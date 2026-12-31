"""The open sessions of Hysteria2 that outlive their key or its secret (services/hysteria_sessions.py). The core
is access_world.HysteriaCore: one kick ends one session, at its next traffic."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from access_world import ADMIN, ANN, BOB, MB, HysteriaCore, World

from adapters.id_generator import IdGenerator
from models.dto import VpnKey
from models.enums import QuotaPeriod
from repositories import vpn_keys
from services import hysteria_sessions
from services.hysteria_sessions import HysteriaSessions, hysteria_sessions_loop


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path)
    yield world
    await world.db.close()


def _sessions(world: World) -> HysteriaSessions:
    assert world.hysteria.sessions is not None
    return world.hysteria.sessions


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


async def _another_secret(world: World, key: VpnKey) -> None:
    await world.hysteria.rotate_secret(key.id)


TakeAway = Callable[[World, VpnKey], Awaitable[None]]
GOES = [_revoke, _delete, _block, _too_many_devices, _term_ends, _another_secret]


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
    (revoked, first), (paused, second) = await _online(world, 0), await _online(world, 0, BOB)

    async def query_online_ids() -> dict[str, int]:
        return {first: 0, second: 0}  # what the adapter makes of it

    monkeypatch.setattr(world.core, "query_online_ids", query_online_ids)
    await _revoke(world, revoked)
    assert not await _sessions(world).look()
    await world.access.pause_user(ADMIN, BOB)
    assert (await world.key(paused.id)).suspended_at and not world.core.kicks


async def test_a_session_that_moves_nothing_is_looked_at_once_a_minute(world: World) -> None:
    key, label = await _online(world, 2)
    await _revoke(world, key)
    assert [await _sessions(world).look() for _ in range(3)] == [True, False, False]
    assert world.core.move(label) is False and not world.core.kicks, "so many kicks were one"
    assert [await _sessions(world).look() for _ in range(2)] == [True, False]
    assert world.core.move(label) is False
    assert not await _sessions(world).look() and not world.core.kicks


async def test_a_restart_of_the_bot_loses_no_session(world: World) -> None:
    """A run of «Компрометация» that changes REALITY too restarts it a few seconds after the change of the secrets."""
    keys, labels = zip(*[await _online(world, 2, owner) for owner in (ANN, ANN, ANN, BOB)], strict=True)
    for goes, key in zip((_delete, _revoke, _another_secret), keys, strict=False):
        await goes(world, key)
    restarted = HysteriaSessions(stats=world.core, vpn_keys=world.vpn_keys)
    for left in (1, 0):
        assert await restarted.look()
        assert [world.core.move(label, down=1) for label in labels] == [False, False, False, True]
        assert list(world.core.sessions.values()) == [left] * 3 + [2]
    assert not await restarted.look()


async def test_only_what_came_in_with_a_key_of_the_bot_is_ended(world: World) -> None:
    """A paused key is AccessStateService's; with `auth.type: password` the core calls everybody «user»."""
    _, label = await _online(world, 1)
    await world.access.pause_user(ADMIN, ANN)
    world.core.kicked.clear()
    world.core.sessions |= {"user": 3, "hy2_unknown": 1}
    await _sessions(world).look()
    assert world.core.kicked == [["hy2_unknown"]] and world.core.sessions[label] == 1
    assert IdGenerator().hysteria2_label().startswith(hysteria_sessions._LABEL_PREFIX)


async def test_the_database_is_asked_for_those_who_are_online(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """In pages, and not for every key there is: a look a minute, on a small server."""
    monkeypatch.setattr(vpn_keys, "_IDS_PER_QUERY", 2)
    there = {(await _online(world, 1))[1] for _ in range(3)}
    await _online(world, 0)
    foreign = {f"hy2_unknown{n}": 1 for n in range(4)}
    world.core.sessions |= foreign
    asked: list[Sequence[object]] = []
    execute = world.db.conn.execute

    def spy(sql: str, parameters: Sequence[object] = ()) -> Any:
        if "email_label IN" in sql:
            asked.append(parameters)
        return execute(sql, parameters)

    monkeypatch.setattr(world.db.conn, "execute", spy)
    await _sessions(world).look()
    assert world.core.kicked == [sorted(foreign)]
    assert [label for _, *labels in asked for label in labels] == sorted(there | foreign.keys()) and len(asked) == 4
    asked.clear()
    world.core.sessions.clear()
    assert not await _sessions(world).look() and not asked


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

    for call in ("query_all", "query_online_ids", "kick"):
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

async def _with_another_secret(world: World, key: VpnKey) -> str:
    """The auth id of whoever comes in from now on."""
    auth_id = await world.auth_id(await world.hysteria.rotate_secret(key.id))
    assert auth_id is not None
    return auth_id


async def test_only_the_sessions_of_the_old_secret_end(world: World) -> None:
    """The key has the same label, and one of them keeps quiet: its kick waits for it, whatever the owner does
    who is back with the new link."""
    key, label = await _online(world, 2)
    new = await _with_another_secret(world, key)
    world.core.sessions[new] = 2
    for left in (1, 0):
        for _ in range(3):
            await _sessions(world).look()
            assert world.core.move(new, down=MB)
        assert world.core.move(label) is False and world.core.sessions == {label: left, new: 2}
    assert not await _sessions(world).look() and not world.core.kicks
    assert {auth_id for kick in world.core.kicked for auth_id in kick} == {label}


async def test_every_secret_has_sessions_of_its_own(world: World) -> None:
    key, first = await _online(world, 1)
    auth_ids = [first]
    for _ in range(2):
        auth_ids.append(await _with_another_secret(world, key))
        world.core.sessions[auth_ids[-1]] = 1
    await _sessions(world).look()
    assert len(set(auth_ids)) == 3 and world.core.kicked == [sorted(auth_ids[:2])]
    assert [world.core.move(auth_id) for auth_id in auth_ids] == [False, False, True]
    await _revoke(world, key)
    await _sessions(world).look()
    assert world.core.kicked[1:] == [auth_ids[2:]] and world.core.move(auth_ids[2]) is False


async def test_a_pause_closes_the_sessions_of_both_secrets(world: World) -> None:
    key, label = await _online(world, 1)
    new = await _with_another_secret(world, key)
    world.core.sessions[new] = 1
    await world.access.pause_user(ADMIN, ANN)
    assert world.core.kicked == [sorted([label, new])]
    for auth_id in (label, new):
        assert world.core.move(auth_id) is False and (await world.key(key.id)).suspended_at is None
        await world.access.settle_due()
    assert (await world.key(key.id)).suspended_at, "closed once nobody is online"


async def test_the_traffic_of_both_secrets_is_one_count(world: World) -> None:
    key, label = await _online(world, 1)
    world.core.move(label, down=3 * MB)
    await world.poll()
    new = await _with_another_secret(world, key)
    world.core.move(label, down=MB)
    world.core.move(new, down=2 * MB)
    for _ in range(2):
        await world.poll()
        stats = await world.traffic.get_by_key_id(key.id)
        assert stats is not None and stats.downloaded_bytes == 6 * MB
    assert await world.core.query_online() == {label: 1}


async def test_the_key_keeps_its_name(world: World) -> None:
    key, label = await _online(world, 0)
    link = await world.link(key)
    changed = await world.hysteria.rotate_secret(key.id)
    old, new = str(key.payload["secret"]), str(changed.payload["secret"])
    assert changed.email_label == label and old != new
    assert await world.link(changed) == link.replace(old, new)


# ── the loop ──────────────────────────────────────────────────────────────────

class _Script(HysteriaSessions):
    """Answers the looks of the loop by *script*; an exception is raised."""

    def __init__(self, *script: bool | Exception) -> None:
        super().__init__(stats=HysteriaCore(), vpn_keys=SimpleNamespace())  # type: ignore[arg-type]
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


@pytest.mark.parametrize("goes", GOES, ids=lambda goes: goes.__name__.strip("_"))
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


async def test_the_loop_pauses_before_it_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A handshake that was let in just before a change is online by then, and counted with the others."""
    steps: list[object] = []
    sessions, sleep = _Script(False, True, False), asyncio.sleep
    look, wait_for_change = sessions.look, sessions.wait_for_change

    async def looks() -> bool:
        steps.append("look")
        return await look()

    async def waits(seconds: float) -> None:
        steps.append("wait")
        await wait_for_change(seconds)

    async def pauses(seconds: float) -> None:
        steps.append(seconds)
        await sleep(0)

    monkeypatch.setattr(sessions, "look", looks)
    monkeypatch.setattr(sessions, "wait_for_change", waits)
    monkeypatch.setattr(asyncio, "sleep", pauses)
    sessions.changed()
    task = asyncio.create_task(hysteria_sessions_loop(sessions))
    try:
        await _until(sessions.looked)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert steps[:6] == ["look", "wait", 1, "look", 1, "look"]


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
