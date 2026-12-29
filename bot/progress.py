"""The progress of a long operation in ONE Telegram message (D).

The message is a list of the operation's steps, each with its state:

    ⚪ waits · 🔄 runs · ✅ done · ❌ failed · ⏭ skipped

and, under the list for as long as the operation runs, its activity: stars growing
1 → 6 and back to 1 («*», «**», … «******», «*») and, on the line right below them, the
percentage when the running step has a measurable progress (pytest: passed of collected; a
reconcile: N of M)::

    ***
    42%

The stars move with TIME, once per :data:`PROGRESS_EDIT_INTERVAL_SECONDS`,
whether or not the operation has anything new to say. The order is always: the plan with
every step ⚪ and «Подтвердить» (:meth:`ProgressMessage.show_plan`), then, after the
confirmation, the run (:meth:`ProgressMessage.run`), then the result
(:meth:`ProgressMessage.finish`).

This is the ONLY look of work in progress in the bot (tests/test_waiting_texts.py). A short
operation — a check over SSH, a DNS look-up — uses :func:`working`: the same message, shown
only when the work takes longer than :data:`SHOW_AFTER_SECONDS`.

Two kinds of edits, never mixed:

* a FRAME (:meth:`ProgressMessage.push`, the animation) edits the message in place and
  NEVER sends a new one. A message that is gone ends the frames, a 429 is waited out in
  full (``retry_after``), any other failure skips the frame;
* the plan, the first screen and the result (``edit``,
  :func:`bot.messages.safe_edit_message_text`) must arrive: a message that can no longer be
  edited is sent anew.

The animation is stopped and AWAITED before the result is written (:meth:`ProgressMessage.end`),
so no late frame lands on top of it. A failed edit never fails the operation.

Time: every wait of a progress message — the throttle, the animation's tick, and the
pollers that run next to an operation (the relay's ``update-status``) — goes through
its :class:`Timer` (``now`` + ``wait``). Production uses real time (:data:`TIMER`);
a test hands a fake one that moves only when the test says so (tests/fake_timer.py),
so no progress test depends on how fast the host is.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar, cast

from aiogram.types import InaccessibleMessage, InlineKeyboardMarkup, Message

from bot import messages
from i18n import t
from services.auto_refresh import RefreshBackoff
from services.notices import with_ok
from utils.formatting import h

logger = logging.getLogger(__name__)

# The progress message is edited no more often than this (Telegram throttles edits
# of one message, and a step can take well under a second).
PROGRESS_EDIT_INTERVAL_SECONDS = 3.0
ICONS = {"wait": "⚪", "run": "🔄", "ok": "✅", "fail": "❌", "skip": "⏭"}
STATES = frozenset(ICONS)
MAX_STARS = 6
# :func:`working` shows nothing for work that ends sooner: the screen must not blink.
SHOW_AFTER_SECONDS = 1.0
# The result waits out a flood control the frames ran into, but no longer than this.
MAX_FLOOD_WAIT_SECONDS = 300.0

T = TypeVar("T")
# (message, text, *, reply_markup) → bool: how the plan and the result are written.
Edit = Callable[..., Awaitable[bool]]
# (text, reply_markup) → bool: how a frame is written — False: the message is gone. It never
# sends a message; a 429 is RefreshBackoff.
Frame = Callable[[str, InlineKeyboardMarkup | None], Awaitable[bool]]


class Timer:
    """Real time: what a progress message (and a poller next to it) reads and waits with.

    :meth:`now` is a monotonic clock in seconds; :meth:`wait` waits for *event* at
    most *timeout* seconds and says whether it is set. A test swaps in a fake one
    (``bot.progress.TIMER``, or the ``timer`` of a :class:`ProgressMessage`)."""

    def now(self) -> float:
        return time.monotonic()

    async def wait(self, event: asyncio.Event, timeout: float) -> bool:
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except TimeoutError:
            return event.is_set()
        return True


# The timer a ProgressMessage gets when it is given none (read when it is built).
TIMER = Timer()


def current_timer() -> Timer:
    return TIMER


@dataclass
class Step:
    key: str
    title: str
    state: str = "wait"
    done: int | None = None
    total: int | None = None
    note: str = ""
    # A progress known as a percentage only (a download): shown under the stars.
    share: int | None = None

    @property
    def percent(self) -> int | None:
        if self.share is not None:
            return max(0, min(100, self.share))
        if self.done is None or not self.total:
            return None
        return max(0, min(100, self.done * 100 // self.total))


def stars(tick: int) -> str:
    """The line of stars: 1 → 6, then 1 again."""
    return "*" * (tick % MAX_STARS + 1)


def activity(steps: Sequence[Step], tick: int) -> str:
    """What moves under the list: the stars and, on a line of its own right below them, the
    running step's percentage when it has one."""
    running = [step.percent for step in steps if step.state == "run"]
    percent = running[-1] if running else None
    return stars(tick) if percent is None else f"{stars(tick)}\n{percent}%"


def render_steps(title: str, steps: Sequence[Step], *, tick: int | None = None, footer: str = "") -> str:
    """The message: *title*, one line per step, the :func:`activity` of an operation that runs
    (*tick* None: none — the plan and the result), then *footer*.
    *title* and *footer* are HTML already; a step's title and note are escaped."""
    lines = [title, ""]
    for step in steps:
        line = f"{ICONS.get(step.state, '•')} {h(step.title)}"
        if step.total:
            line += f" — {step.done or 0}/{step.total}"
        if step.note:
            line += f" — {h(step.note)}"
        lines.append(line)
    if tick is not None:
        lines += ["", activity(steps, tick)]
    if footer:
        lines += ["", footer]
    return "\n".join(lines)


@dataclass
class ProgressMessage:
    """One message drawn with :func:`render_steps`: frames at most once per *interval* while
    the operation runs, then its result."""

    message: Message | InaccessibleMessage | None
    title: str
    steps: list[Step]
    interval: float = PROGRESS_EDIT_INTERVAL_SECONDS
    timer: Timer = field(default_factory=current_timer)
    edit: Edit | None = None
    frame: Frame | None = None
    # The message is one of its own under *source*, sent by the first frame (or the result).
    source: Message | None = None
    footer: str = ""
    # The keyboard every progress edit carries while the operation runs (only «📄 Лог»
    # — never a button that does nothing or that starts the run again); None: none.
    markup: InlineKeyboardMarkup | None = None
    tick: int = 0
    edits: int = 0
    _last_at: float | None = field(default=None, repr=False)
    _last_text: str | None = field(default=None, repr=False)
    # Telegram's flood control: no frame before this time of the timer.
    not_before: float = field(default=0.0, repr=False)
    # The message is gone or the result is written: no frame any more.
    _over: bool = field(default=False, repr=False)
    # One edit of the message at a time: the result never overtakes a frame on its way.
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _stop: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _animation: asyncio.Task[None] | None = field(default=None, repr=False)

    # ── the state ─────────────────────────────────────────────────────────────

    def step(self, key: str) -> Step:
        for step in self.steps:
            if step.key == key:
                return step
        raise KeyError(key)

    def set(self, key: str, state: str, *, done: int | None = None, total: int | None = None,
            note: str | None = None, share: int | None = None) -> None:
        """A step's state (and its measurable progress / note). Shown by the next push."""
        if state not in STATES:
            raise ValueError(state)
        step = self.step(key)
        step.state, step.share = state, share
        if done is not None:
            step.done = done
        if total is not None:
            step.total = total
        if note is not None:
            step.note = note

    def start(self, key: str, *, note: str | None = None) -> None:
        """*key* runs; every step before it that still waits is done."""
        for step in self.steps:
            if step.key == key:
                break
            if step.state in ("wait", "run"):
                step.state = "ok"
        self.set(key, "run", note=note)

    def stage(self, key: str, done: int | None = None, total: int | None = None) -> None:
        """A service's ``on_stage`` (utils/stages.py): *key* runs now, *done* of *total* of it. A
        stage the list does not have changes nothing: it never fails the operation."""
        if any(step.key == key for step in self.steps):
            self.start(key)
            self.set(key, "run", done=done, total=total)

    def fail_at(self, key: str, note: str | None = None) -> None:
        """*key* failed: every step before it that still waits or runs is done (the
        operation got past it), *key* is ❌, a step after it that runs waits again."""
        failed = False
        for step in self.steps:
            if step.key == key:
                failed = True
                step.state = "fail"
                if note is not None:
                    step.note = note
            elif not failed and step.state in ("wait", "run"):
                step.state = "ok"
            elif failed and step.state == "run":
                step.state = "wait"
        if not failed:
            raise KeyError(key)

    def fail_running(self, note: str | None = None) -> None:
        """The running step (else the first waiting one) failed; the rest stays ⚪."""
        running = [s for s in self.steps if s.state == "run"] or [s for s in self.steps if s.state == "wait"][:1]
        for step in running[-1:]:
            step.state = "fail"
            if note is not None:
                step.note = note

    def complete(self) -> None:
        """Every step that still waits or runs is done."""
        for step in self.steps:
            if step.state in ("wait", "run"):
                step.state = "ok"

    # ── the message ───────────────────────────────────────────────────────────

    def text(self, *, activity: bool = True) -> str:
        return render_steps(self.title, self.steps, tick=self.tick if activity else None, footer=self.footer)

    async def _write(self, text: str, markup: InlineKeyboardMarkup | None) -> bool:
        """The plan or the result: it must arrive (``edit`` sends a new message when the old
        one cannot be edited)."""
        edit = self.edit or messages.safe_edit_message_text
        async with self._lock:
            try:
                if self.message is None and self.source is not None:
                    self.message = await self.source.answer(text, reply_markup=markup)
                else:
                    await edit(self.message, text, reply_markup=markup)
            except Exception as exc:
                # An edit never fails the operation it reports on.
                logger.warning("Progress message edit failed: %s: %s", type(exc).__name__, exc)
                return False
            self._sent(text)
        return True

    def _sent(self, text: str) -> None:
        self._last_text = text
        self._last_at = self.timer.now()
        self.edits += 1

    async def _draw(self, text: str, markup: InlineKeyboardMarkup | None) -> bool:
        if self.frame is not None:
            return await self.frame(text, markup)
        if self.message is None and self.source is not None:
            try:
                self.message = await self.source.answer(text, reply_markup=markup)
            except Exception as exc:
                # Tried once: a second try could leave two of them. The result is sent as usual.
                logger.warning("Progress message not sent: %s: %s", type(exc).__name__, exc)
                return False
            return True
        return await messages.edit_message_for_refresh(self.message, text, reply_markup=markup)

    async def show_plan(self, markup: InlineKeyboardMarkup | None) -> bool:
        """The plan: every step ⚪, no activity line, *markup* (with «Подтвердить»)."""
        return await self._write(self.text(activity=False), markup)

    async def open(self) -> bool:
        """The first screen of the run, stars included. Like the plan it must arrive: after the
        bot's restart a message that is gone is replaced by a new one here, once."""
        text = self.text()
        self.tick += 1
        return await self._write(text, self.markup)

    async def push(self, *, force: bool = False, markup: InlineKeyboardMarkup | None = None) -> bool:
        """One frame, when *interval* has passed since the last edit (or *force*) and the text
        changed. True when it went out. Never a new message."""
        now = self.timer.now()
        if self._over or now < self.not_before or self._lock.locked():
            return False  # a frame on its way: the next one shows this change
        if not force and self._last_at is not None and now - self._last_at < self.interval:
            return False
        async with self._lock:
            text = self.text()
            self.tick += 1
            if text == self._last_text and not force:
                return False
            self._last_at = now  # a failed frame is not tried again before its time
            try:
                alive = await self._draw(text, markup if markup is not None else self.markup)
            except RefreshBackoff as exc:
                self.not_before = self.timer.now() + exc.seconds
                logger.info("Progress message: Telegram asks to wait %.0f s", exc.seconds)
                return False
            except Exception as exc:
                logger.warning("Progress frame skipped: %s: %s", type(exc).__name__, exc)
                return False
            if not alive:
                self._over = True  # nobody sees the frames; the result is still written
                return False
            self._sent(text)
        return True

    @property
    def gone(self) -> bool:
        """A frame found no message to edit: nobody sees what moves here any more."""
        return self._over

    async def animate(self, stop: asyncio.Event) -> None:
        """Until *stop*: one frame per *interval* (the stars move between the step changes;
        a step change waits for the next tick)."""
        while not stop.is_set():
            await self.push()
            await self.timer.wait(stop, self.interval)

    async def _animate_after(self, delay: float) -> None:
        if delay > 0 and await self.timer.wait(self._stop, delay):
            return
        await self.animate(self._stop)

    def begin(self, *, delay: float = 0.0) -> None:
        """The animation starts (after *delay* seconds) and goes on until :meth:`end`."""
        if self._animation is None:
            self._stop = asyncio.Event()
            self._animation = asyncio.create_task(self._animate_after(delay))

    async def stop(self) -> None:
        """The animation is over and its last frame has landed: nothing is drawn any more."""
        animation, self._animation = self._animation, None
        if animation is not None:
            self._stop.set()
            await asyncio.gather(animation, return_exceptions=True)

    async def end(self) -> None:
        """:meth:`stop`, and a flood control the frames ran into is waited out: what is written
        next arrives."""
        if self._animation is None:
            return
        await self.stop()
        flood = min(self.not_before - self.timer.now(), MAX_FLOOD_WAIT_SECONDS)
        if flood > 0:
            await self.timer.wait(asyncio.Event(), flood)

    async def abort(self) -> None:
        """:meth:`end` of an operation cut off (the bot stops): nothing is waited for."""
        animation, self._animation = self._animation, None
        if animation is not None:
            animation.cancel()
            await asyncio.gather(animation, return_exceptions=True)

    async def run(self, work: Awaitable[T]) -> T:
        """Await *work* while the message animates; the animation ends with it."""
        self.begin()
        try:
            result = await work
        except asyncio.CancelledError:
            await self.abort()
            raise
        except BaseException:
            await self.end()
            raise
        await self.end()
        return result

    async def finish(self, footer: str = "", markup: InlineKeyboardMarkup | None = None) -> bool:
        """The result: the steps as they ended, *footer*, *markup* — always sent."""
        self.footer = footer
        return await self.result(self.text(activity=False), markup)

    async def result(self, text: str, markup: InlineKeyboardMarkup | None = None) -> bool:
        """The result with a text of its own, in place of the steps — always sent."""
        await self.end()
        self._over = True
        return await self._write(text, markup)

    async def withdraw(self) -> None:
        """The result is a message or a file of its own: the progress one goes away."""
        await self.end()
        self._over = True
        if self.message is not None and self.source is not None:
            try:
                await cast(Message, self.message).delete()
            except Exception as exc:
                logger.info("A progress message stays in the chat: %s: %s", type(exc).__name__, exc)

    async def give_back(self) -> None:
        """The work failed and the reason is told elsewhere: the screen it was started from is
        shown again with its buttons (a message of its own ends with ❌) — never a list that
        stands still."""
        if not self.edits:
            return  # nothing was shown
        before = getattr(self.message, "html_text", None) if self.source is None else None
        if isinstance(before, str) and before:
            await self.result(before, getattr(self.message, "reply_markup", None))
            return
        self.fail_running()
        await self.finish(markup=with_ok())


def running_step(steps: Sequence[Step]) -> Step | None:
    return next((step for step in reversed(steps) if step.state == "run"), None)


def steps_of(pairs: Sequence[tuple[str, str]], **states: Any) -> list[Step]:
    """Steps from (key, title) pairs; ``key=state`` sets an initial state."""
    return [Step(key=key, title=title, state=str(states.get(key, "wait"))) for key, title in pairs]


@contextlib.asynccontextmanager
async def working(
    message: Message | InaccessibleMessage | None,
    title: str,
    steps: str | Sequence[tuple[str, str]],
    *,
    reply: bool = False,
    beside: bool = False,
    handled: tuple[type[BaseException], ...] = (),
) -> AsyncIterator[ProgressMessage]:
    """A short operation behind a button: *message* shows it with :func:`render_steps` once it
    takes longer than :data:`SHOW_AFTER_SECONDS` (quicker: nothing is shown), and the animation
    is over when the block ends — the caller writes the result then::

        async with working(callback.message, title, t("relay_step_check")):
            report = await service.check(...)
        await safe_edit_message_text(callback.message, text_of(report), reply_markup=...)

    *steps*: the stages of the work as (key, title) — the block moves them with
    :meth:`ProgressMessage.start` —, or the title of its only one. *reply*: the admin typed
    something (*message* is theirs): the progress is a message of its own, and so is the
    result (:meth:`ProgressMessage.result`). *beside*: *message* is a card that waits for a
    decision (bot/decision_card.py): it keeps its buttons for another try, the progress is a
    message of its own that goes away with the work. An exception goes on to the caller; *handled*
    are those it shows in this very message, any other one brings the screen back."""
    pairs = [("work", steps)] if isinstance(steps, str) else list(steps)
    own = reply or beside
    view = ProgressMessage(None if own else message, title, steps_of(pairs),
                           source=cast("Message | None", message) if own else None)
    view.start(pairs[0][0])
    view.begin(delay=SHOW_AFTER_SECONDS)
    try:
        yield view
    except asyncio.CancelledError:
        await view.abort()
        raise
    except BaseException as exc:
        await view.end()
        if beside:
            await view.withdraw()
        elif not isinstance(exc, handled):
            await view.give_back()
        raise
    await (view.withdraw() if beside else view.end())


def reading(
    message: Message | InaccessibleMessage | None, title: str,
) -> contextlib.AbstractAsyncContextManager[ProgressMessage]:
    """:func:`working` of a screen whose data is asked for first — a helper on the host, a relay,
    Cloudflare, GitHub: the message says so when the answer takes long."""
    return working(message, title, t("progress_step_read"))
