"""tests/fake_timer.py — the fake clock every progress message runs on."""

from __future__ import annotations

import asyncio

import pytest
from fake_timer import FakeTimer


async def test_advance_wakes_the_due_waiter_and_settles_when_it_parks_again() -> None:
    timer = FakeTimer()
    event = asyncio.Event()
    woke = 0

    async def poller() -> None:
        nonlocal woke
        while not await timer.wait(event, 5):
            woke += 1

    task = asyncio.create_task(poller())
    await timer.parked(1)
    assert await timer.advance(4) == 0 and woke == 0
    assert await timer.advance(1) == 1 and woke == 1 and timer.waiting == 1
    event.set()
    await task
    assert timer.waiting == 0


async def test_a_waiter_that_never_parks_again_fails_fast_with_a_reason() -> None:
    """Without a bound, advance() waited for the next park forever: the test hung
    until pytest-timeout (120 s) and failed with a bare Timeout."""
    timer = FakeTimer()
    task = asyncio.create_task(timer.wait(asyncio.Event(), 5))  # one wait, then done
    await timer.parked(1)
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(AssertionError, match="1 of 2 waits parked"):
        await timer.advance(5, timeout=0.2)
    assert loop.time() - started < 5
    assert await task is False
    assert await timer.advance(5, settle=False) == 0
