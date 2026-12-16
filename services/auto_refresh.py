from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Hashable

logger = logging.getLogger(__name__)

# The server-status panel re-renders every few seconds. A 3s cadence keeps the panel
# visibly "live" for a human while staying clear of Telegram's per-message edit flood
# control (one ``editMessageText`` of the same message_id every second reliably trips
# HTTP 429). It is safe because the snapshot is served from a background sampler's
# cache (which keeps sampling once a second regardless of this interval), so the render
# never blocks; a 429 that comes anyway is waited out (:class:`RefreshBackoff`).
DEFAULT_INTERVAL_SECONDS = 3.0


class RefreshBackoff(Exception):
    """Raised by a refresh: the target asks to wait *seconds* before the next try
    (Telegram's flood control, ``retry_after``). The loop waits that long — never
    less than its interval — and goes on; the screen stays."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"retry after {seconds}s")
        self.seconds = max(0.0, float(seconds))


class LiveRefreshManager:
    """Runs a periodic refresh loop per on-screen panel — for as long as the panel is
    on screen, with no lifetime cap.

    Each open panel is tracked by an arbitrary hashable ``key`` (the bot layer uses
    ``(chat_id, message_id)``) and belongs to an ``owner`` (the user who opened it).
    At most ONE loop runs per key: starting a loop for a key that already has one
    cancels the old one first, so a panel never has two loops fighting over the same
    message. A loop ends when, and only when:

    * the user left the panel: :meth:`cancel` (a screen replaced it) or
      :meth:`cancel_owner` (the user pressed any other button or opened another
      screen — bot/middlewares/live_refresh.py);
    * the ``refresh`` callback reports the target gone (returns ``False``): the
      message was deleted or can no longer be edited, the chat blocked the bot, the
      viewer lost the right to see it;
    * the process shuts down (:meth:`cancel_all`).

    No timer ends it. A failed tick is skipped; a :class:`RefreshBackoff` is waited out
    and the loop goes on. The loops are tasks of this process: a restart of the bot
    leaves none behind (the panel then simply stops moving).

    ``sleep`` is injectable so tests drive the loop without real waiting.
    """

    def __init__(
        self,
        *,
        interval: float = DEFAULT_INTERVAL_SECONDS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._interval = interval
        self._sleep = sleep
        self._tasks: dict[Hashable, asyncio.Task[None]] = {}
        self._owners: dict[Hashable, Hashable] = {}

    def start(
        self,
        key: Hashable,
        *,
        refresh: Callable[[], Awaitable[bool]],
        owner: Hashable | None = None,
    ) -> None:
        """Begin (or restart) the refresh loop for ``key``, on behalf of ``owner``."""
        self.cancel(key)
        task = asyncio.create_task(self._run(key, refresh))
        self._tasks[key] = task
        if owner is not None:
            self._owners[key] = owner
        task.add_done_callback(functools.partial(self._forget, key))

    def cancel(self, key: Hashable) -> None:
        """Stop the refresh loop for ``key`` if one is running."""
        self._owners.pop(key, None)
        task = self._tasks.pop(key, None)
        if task is not None and not task.done():
            task.cancel()

    def cancel_owner(self, owner: Hashable) -> int:
        """Stop every loop of ``owner`` (they left their panels); how many were running."""
        keys = [key for key, who in self._owners.items() if who == owner]
        for key in keys:
            self.cancel(key)
        return len(keys)

    def cancel_all(self) -> list[asyncio.Task[None]]:
        """Stop every loop (the process is shutting down); the tasks that were cancelled."""
        tasks = [task for task in self._tasks.values() if not task.done()]
        for key in list(self._tasks):
            self.cancel(key)
        return tasks

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Cancel every loop and wait for them to finish, at most *timeout* seconds.

        ``cancel_all`` alone only requested the cancellation (audit Z04-043): the
        loops could still be editing a message while the bot session and the
        database closed under them. A loop still running after *timeout* is
        logged and left; shutdown goes on.
        """
        tasks = self.cancel_all()
        if not tasks:
            return
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout)
        except TimeoutError:
            logger.warning(
                "Live refresh: %d of %d loop(s) still running %.0fs after cancel",
                sum(1 for task in tasks if not task.done()), len(tasks), timeout,
            )

    def active(self, key: Hashable) -> bool:
        """Return whether a refresh loop is currently running for ``key``."""
        task = self._tasks.get(key)
        return task is not None and not task.done()

    def active_keys(self) -> list[Hashable]:
        return [key for key in self._tasks if self.active(key)]

    def _forget(self, key: Hashable, task: asyncio.Task[None]) -> None:
        # Only drop the entry if it still points at the task that just finished;
        # a concurrent ``start`` may have already replaced it.
        if self._tasks.get(key) is task:
            del self._tasks[key]
            self._owners.pop(key, None)

    async def _run(self, key: Hashable, refresh: Callable[[], Awaitable[bool]]) -> None:
        delay = self._interval
        while True:
            # The next tick is counted from the end of the previous one (and of any
            # back-off it asked for): a long wait never turns into a burst of catch-up
            # edits that would trip the flood control again.
            await self._sleep(delay)
            delay = self._interval
            try:
                alive = await refresh()
            except asyncio.CancelledError:
                raise
            except RefreshBackoff as backoff:
                logger.debug("live refresh of %r: waiting %.1fs (flood control)", key, backoff.seconds)
                delay = max(backoff.seconds, self._interval)
                continue
            except Exception:
                logger.debug("live refresh tick failed for %r", key, exc_info=True)
                continue  # a transient failure: the screen stays, the next tick tries again
            if not alive:
                return
