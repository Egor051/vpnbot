"""Long operations the bot watches across a lost connection and its own restart.

A long operation runs somewhere the bot does not own — a relay's deploy in the agent's
transient unit (services/relays.py), later the cores' and the OS packages' updates — and
reports its state in a status the bot can ask for (the relay's ``update-status``). The
connection that started it can die (ssh exit 255, a timeout, the bot's own SIGTERM while
``redeploy.sh`` restarts it); the operation goes on. This module is the one mechanism that
keeps watching it:

* :class:`TrackedOps` — what is being watched, persisted in ``schema_meta`` (one bounded
  JSON value: at most :data:`MAX_OPS`, none older than :data:`MAX_AGE_SECONDS`): the kind,
  the target, when it started, the chat and the message that show it, who started it. At
  startup every stored operation of a kind someone registered a resumer for is handed to
  it (:meth:`TrackedOps.resume_on_startup`); :meth:`TrackedOps.shutdown` marks the process
  as stopping — a connection that dies then is the bot's own stop, never the operation's
  failure — and cancels the followers it spawned.
* :func:`follow` — the loop that asks the status until the operation is over: every
  *interval* through the caller's timer (bot/progress.py's, so a test moves the clock), an
  answer judged by the caller (``stale`` — not this run's: an old status file; ``running``;
  ``finished``), a start that is never confirmed (only stale answers for *start_grace*,
  or none at all for *limit*) and an operation that never ends within *limit*.

Nothing here talks to a host or to Telegram: the fetch, the judge and the progress
callback are the caller's (services → adapters for the fetch, the handler for the view).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from services.errors import ServiceError

logger = logging.getLogger(__name__)

META_KEY = "tracked_ops"
# Bounded: a stored list never grows past this (the oldest goes first), and an operation
# older than this is dropped when the list is read — its follower gave up long ago.
MAX_OPS = 32
MAX_AGE_SECONDS = 24 * 3600
# A judge's verdicts.
STALE = "stale"
RUNNING = "running"
FINISHED = "finished"
# follow()'s outcomes.
OUTCOME_FINISHED = "finished"
OUTCOME_UNCONFIRMED = "unconfirmed"
OUTCOME_TIMEOUT = "timeout"


class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class Waiter(Protocol):
    """bot/progress.py's Timer: ``now`` (monotonic seconds) and ``wait`` (an event, at most
    *timeout* seconds; True when it is set)."""

    def now(self) -> float: ...

    async def wait(self, event: asyncio.Event, timeout: float) -> bool: ...


@dataclass(frozen=True, slots=True)
class TrackedOp:
    """One watched operation. *started_at*: unix seconds when the bot started it (the
    status it later reads must not be older — see :func:`fresh`)."""

    kind: str
    target: str
    started_at: int
    initiator: int
    chat_id: int | None = None
    message_id: int | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    def as_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "target": self.target, "started_at": self.started_at,
                "initiator": self.initiator, "chat_id": self.chat_id, "message_id": self.message_id,
                "data": dict(self.data)}

    @classmethod
    def from_json(cls, raw: object) -> TrackedOp | None:
        """None for anything that is not a stored operation (a hand-edited or a damaged value)."""
        if not isinstance(raw, Mapping):
            return None
        kind, target, started, initiator = raw.get("kind"), raw.get("target"), raw.get("started_at"), raw.get("initiator")
        if not (isinstance(kind, str) and kind and isinstance(target, str) and target):
            return None
        if not (isinstance(started, int) and not isinstance(started, bool) and isinstance(initiator, int)):
            return None
        chat, message, data = raw.get("chat_id"), raw.get("message_id"), raw.get("data")
        return cls(kind=kind[:64], target=target[:128], started_at=started, initiator=initiator,
                   chat_id=chat if isinstance(chat, int) and not isinstance(chat, bool) else None,
                   message_id=message if isinstance(message, int) and not isinstance(message, bool) else None,
                   data=dict(data) if isinstance(data, Mapping) else {})


Resumer = Callable[[TrackedOp], Awaitable[None]]


class TrackedOps:
    """The watched operations of this bot (persisted) and their followers (this process)."""

    def __init__(self, store: MetaStore, *, clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self.clock = clock
        self._lock = asyncio.Lock()
        self._resumers: dict[str, Resumer] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._stopping = asyncio.Event()

    # ── the process ──────────────────────────────────────────────────────────
    @property
    def stopping(self) -> bool:
        """The bot is shutting down: a connection that dies now died with it."""
        return self._stopping.is_set()

    @property
    def stop_event(self) -> asyncio.Event:
        """Set when the bot stops (:func:`follow`'s *stop*)."""
        return self._stopping

    def register(self, kind: str, resumer: Resumer) -> None:
        """Who follows *kind* again after a restart (one per kind)."""
        self._resumers[kind] = resumer

    def spawn(self, work: Awaitable[None], *, name: str) -> asyncio.Task[None]:
        """A follower owned by this registry: :meth:`shutdown` cancels it."""

        async def guarded() -> None:
            try:
                await work
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("tracked operation follower %s failed", name)

        task = asyncio.create_task(guarded(), name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def resume_on_startup(self) -> int:
        """Hand every stored operation of a registered kind to its resumer (each in a task
        of its own); how many were resumed. An operation of a kind nobody registered stays
        stored until it ages out."""
        resumed = 0
        for op in await self.all():
            resumer = self._resumers.get(op.kind)
            if resumer is None:
                continue
            logger.info("Resuming the watch of %s %s (started %d) after a restart", op.kind, op.target, op.started_at)
            self.spawn(resumer(op), name=f"tracked-{op.kind}-{op.target}")
            resumed += 1
        return resumed

    async def shutdown(self) -> None:
        """The bot stops: no follower may report a failure from here on; the followers
        stop and their operations stay stored for the next start."""
        self._stopping.set()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ── the store ────────────────────────────────────────────────────────────
    async def _load(self) -> list[TrackedOp]:
        raw = await self.store.get_meta(META_KEY)
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            logger.warning("schema_meta %s is not JSON — the watched operations are forgotten", META_KEY)
            return []
        items = data if isinstance(data, list) else []
        oldest = int(self.clock()) - MAX_AGE_SECONDS
        ops = [op for op in (TrackedOp.from_json(item) for item in items) if op is not None and op.started_at >= oldest]
        return ops[-MAX_OPS:]

    async def _save(self, ops: list[TrackedOp]) -> None:
        await self.store.set_meta(META_KEY, json.dumps([op.as_json() for op in ops[-MAX_OPS:]], sort_keys=True))

    async def all(self) -> list[TrackedOp]:
        async with self._lock:
            return await self._load()

    async def get(self, kind: str, target: str) -> TrackedOp | None:
        async with self._lock:
            return next((op for op in await self._load() if op.kind == kind and op.target == target), None)

    async def put(self, op: TrackedOp) -> None:
        """Store *op* (replacing the one of the same kind and target)."""
        async with self._lock:
            ops = [o for o in await self._load() if not (o.kind == op.kind and o.target == op.target)]
            await self._save([*ops, op])

    async def swap(self, op: TrackedOp, new: TrackedOp | None) -> None:
        """*op* gives its place to *new* (None: to nothing) in ONE write: a bot that stops now
        finds the one or the other, never both and never none."""
        async with self._lock:
            gone = {(op.kind, op.target)} | ({(new.kind, new.target)} if new is not None else set())
            kept = [o for o in await self._load() if (o.kind, o.target) not in gone]
            await self._save([*kept, new] if new is not None else kept)

    async def annotate(self, kind: str, target: str, data: Mapping[str, Any]) -> None:
        """Merge *data* into the stored operation's (nothing when none is stored)."""
        async with self._lock:
            ops = await self._load()
            for index, op in enumerate(ops):
                if op.kind == kind and op.target == target:
                    ops[index] = TrackedOp(kind=op.kind, target=op.target, started_at=op.started_at,
                                           initiator=op.initiator, chat_id=op.chat_id, message_id=op.message_id,
                                           data={**op.data, **data})
                    await self._save(ops)
                    return

    async def drop(self, kind: str, target: str) -> None:
        async with self._lock:
            ops = await self._load()
            kept = [o for o in ops if not (o.kind == kind and o.target == target)]
            if len(kept) != len(ops):
                await self._save(kept)


# ── following one operation ──────────────────────────────────────────────────
# A unit seen gone while its run still says «running» is believed after this many answers in a
# row, over at least this long: one word of a systemd that is itself being upgraded, or an
# answer read between the unit's end and its verdict, is not the end of the operation.
GONE_POLLS = 3
GONE_SECONDS = 60.0


def steady(
    judge: Callable[[Mapping[str, Any]], str], gone: Callable[[Mapping[str, Any]], bool], *, now: Callable[[], float],
) -> Callable[[Mapping[str, Any]], str]:
    """*judge*, with a ``finished`` that rests only on the operation's unit being *gone* held
    back (``running``) until GONE_POLLS answers in a row said so for GONE_SECONDS."""
    count = 0
    first = 0.0

    def judged(status: Mapping[str, Any]) -> str:
        nonlocal count, first
        verdict = judge(status)
        if verdict != FINISHED or not gone(status):
            count = 0
            return verdict
        if count == 0:
            first = now()
        count += 1
        return FINISHED if count >= GONE_POLLS and now() - first >= GONE_SECONDS else RUNNING

    return judged


def fresh(status_started: object, op_started: int, *, skew: int) -> bool:
    """A status of THIS run: it started no earlier than the bot started it, give or take the
    clocks' *skew* (the status is written by the other host's clock)."""
    return isinstance(status_started, int | float) and not isinstance(status_started, bool) \
        and status_started >= op_started - skew


@dataclass(frozen=True, slots=True)
class FollowResult:
    """How :func:`follow` ended: ``finished`` (*status* is the final one), ``unconfirmed``
    (the operation was never seen running: *reachable* says whether the status could be
    read at all), ``timeout`` (seen running, never finished within the limit)."""

    outcome: str
    status: Mapping[str, Any] | None = None
    confirmed: bool = False
    reachable: bool = False


async def follow(
    fetch: Callable[[], Awaitable[Mapping[str, Any] | None]],
    judge: Callable[[Mapping[str, Any]], str],
    *,
    timer: Waiter,
    interval: float,
    limit: float,
    start_grace: float,
    unreachable_limit: float | None = None,
    confirmed: bool = False,
    on_status: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None,
    stop: asyncio.Event | None = None,
    first_at_once: bool = True,
) -> FollowResult:
    """Ask *fetch* until *judge* says ``finished``.

    * *fetch* raises :class:`ServiceError` while the host cannot be reached (asked again
      next time); None or {}: nothing usable (as unreachable).
    * ``stale`` answers for *start_grace* seconds (counted from the first answer that
      could be read) while the start is not *confirmed*: the operation never started —
      ``unconfirmed``. Once a ``running`` answer was seen it is confirmed for good.
    * Nothing usable at all before the start is confirmed, for *unreachable_limit*
      seconds (default *limit*): ``unconfirmed`` (``reachable`` False). Confirmed and not
      finished after *limit* seconds: ``timeout``.
    * *stop* set (the bot stops): the wait ends at once and CancelledError is raised —
      the caller reports nothing.
    """
    stop = stop or asyncio.Event()
    began = timer.now()
    first_read: float | None = None
    reachable = False
    last: Mapping[str, Any] | None = None
    wait_first = not first_at_once
    while True:
        if wait_first and await timer.wait(stop, interval):
            raise asyncio.CancelledError
        wait_first = True
        status: Mapping[str, Any] | None = None
        with contextlib.suppress(ServiceError):
            status = await fetch()
        if stop.is_set():
            raise asyncio.CancelledError
        now = timer.now()
        if status:
            reachable = True
            if first_read is None:
                first_read = now
            verdict = judge(status)
            if verdict == FINISHED:
                return FollowResult(OUTCOME_FINISHED, status, confirmed=True, reachable=True)
            if verdict == RUNNING:
                confirmed = True
                last = status
                if on_status is not None:
                    await on_status(status)
            elif not confirmed and now - first_read >= start_grace:
                return FollowResult(OUTCOME_UNCONFIRMED, status, confirmed=False, reachable=True)
        if confirmed and now - began >= limit:
            return FollowResult(OUTCOME_TIMEOUT, last, confirmed=True, reachable=reachable)
        if not confirmed and not reachable and now - began >= (limit if unreachable_limit is None else unreachable_limit):
            return FollowResult(OUTCOME_UNCONFIRMED, None, confirmed=False, reachable=False)
        if not confirmed and now - began >= limit:
            return FollowResult(OUTCOME_UNCONFIRMED, None, confirmed=False, reachable=reachable)
