"""A bot.progress.Timer that moves only when the test says so.

Every wait of a progress message — its edit throttle, its animation tick — and of the
pollers next to an operation (a relay's ``update-status``) goes through a Timer. With
this one no such test waits on the real clock: a test parks the waiters, moves time
with :meth:`FakeTimer.advance`, and :meth:`FakeTimer.advance` returns once every
waiter it woke has done its work and parked again. Nothing here sleeps, so the result
does not depend on how fast or loaded the host is (deploy.sh runs the suite on a relay
with one vCPU).
"""

from __future__ import annotations

import asyncio
import contextlib

from bot.progress import Timer

# Real seconds parked()/advance() wait for the woken waiters to park again: far
# above what a step takes even on the one-vCPU deploy host, far below the 120 s
# pytest-timeout that would otherwise end the test with no explanation.
SETTLE_TIMEOUT = 30.0


class FakeTimer(Timer):
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start
        self._waiters: list[tuple[float, asyncio.Future[None], asyncio.Event]] = []
        # How many waits have parked so far (a waiter that wakes and waits again
        # counts again): what advance() and parked() synchronise on.
        self.parks = 0
        self._changed = asyncio.Event()

    def now(self) -> float:
        return self.t

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        if event.is_set():
            return True
        due: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (self.t + timeout, due, event)
        self._waiters.append(entry)
        self.parks += 1
        self._changed.set()
        watcher = asyncio.ensure_future(event.wait())
        try:
            await asyncio.wait({watcher, due}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            watcher.cancel()
            self._waiters.remove(entry)
        return event.is_set()

    @property
    def waiting(self) -> int:
        """How many waits are parked right now."""
        return len(self._waiters)

    async def parked(self, count: int, *, timeout: float = SETTLE_TIMEOUT) -> None:
        """Until *count* waits have parked in total (event-driven, no polling).

        Bounded by *timeout* seconds of REAL time: a woken waiter that finished
        instead of waiting again never parks, and without the bound the test would
        hang until pytest-timeout (120 s of the one-vCPU Phase 1 gate) and fail with
        a bare "Timeout" instead of this message."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while self.parks < count:
            self._changed.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise AssertionError(
                    f"FakeTimer: {self.parks} of {count} waits parked after {timeout:g} s — a woken waiter "
                    "finished instead of waiting again (advance(..., settle=False) for a last step?)"
                )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), remaining)

    async def advance(self, seconds: float, *, settle: bool = True, timeout: float = SETTLE_TIMEOUT) -> int:
        """Move time by *seconds*; every waiter whose deadline has come wakes. With
        *settle*, return once each of them has parked again (it did its step's work),
        within *timeout* seconds of real time. Returns how many woke."""
        self.t += seconds
        # A waiter whose event is already set is on its way out (its task has not run yet):
        # it ends without parking again, so it is not woken nor waited for.
        due = [future for deadline, future, event in self._waiters
               if deadline <= self.t and not future.done() and not event.is_set()]
        target = self.parks + len(due)
        for future in due:
            future.set_result(None)
        if settle:
            await self.parked(target, timeout=timeout)
        return len(due)

    async def drive(self, task: asyncio.Future[object], step: float, *, steps: int = 1000,
                    timeout: float = SETTLE_TIMEOUT) -> int:
        """Move time by *step* until *task* is done; how many steps it took. After each
        step: until every waiter it woke has parked again, or *task* ended (a follower
        that returned its verdict never parks again). At most *steps* steps."""
        loop = asyncio.get_running_loop()
        for taken in range(steps):
            if task.done():
                return taken
            target = self.parks + await self.advance(step, settle=False)
            deadline = loop.time() + timeout
            while self.parks < target and not task.done():
                self._changed.clear()
                changed = asyncio.ensure_future(self._changed.wait())
                try:
                    await asyncio.wait({changed, task}, timeout=max(0.0, deadline - loop.time()),
                                       return_when=asyncio.FIRST_COMPLETED)
                finally:
                    changed.cancel()
                if loop.time() >= deadline and self.parks < target and not task.done():
                    raise AssertionError(f"FakeTimer.drive: {self.parks} of {target} waits parked again "
                                         f"after {timeout:g} s and the task still runs")
        if not task.done():
            raise AssertionError(f"FakeTimer.drive: the task still runs after {steps} steps of {step:g} s")
        return steps
