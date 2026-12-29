"""Admin «All-in-One» section: bring every active subscription to the current settings.

One bulk operation, :meth:`services.key_bundles.KeyBundleService.reconcile_all`: every
subscription gets exactly what its template would give a new one now — the missing
members are created (relay ones too, for every relay that is enabled and «в подписках»)
and the keys the composition no longer holds are REMOVED, which the plan spells out by
server and protocol (:func:`lost_members_block`). Moving the subscriptions of a template
to another one, or applying a changed template, is «🧩 Шаблоны»
(bot/handlers/admin_key_templates.py) — through the same runner.

It starts with a dry run over every active bundle and a plan screen; nothing
is written before the confirmation. The run itself takes one Xray apply per
VLESS key it creates or deletes, so it goes to a background task: the callback
is answered at once, and the progress message (bot/progress.py) lists the steps —
the dry run ✅, «Применение» with N of M subscriptions and its percentage, the report —
edited at most once per :data:`PROGRESS_EDIT_INTERVAL_SECONDS`; the report closes it.
Only one run per process at a time. It is stored (services/tracked_ops.py) while it goes:
a bot that restarts continues it in the same message (:func:`run_bulk`).

While ``SUBSCRIPTION_ENABLED`` is false the section is one screen: what the subscription is and
«✅ Включить подписку» (services/subscription_switch.py: a run of the wizard's «subscription»); on,
it has «⏹ Выключить подписку». Superadmin only, and the bulk run is inert while the flag is off —
every handler checks both itself, so a replayed callback is refused, not just hidden.

«🖥 Серверы» (bot/handlers/admin_servers.py) adds the members of one server and closes a
server through the SAME :data:`runner`, so only one bulk run of any kind goes at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any, Protocol, cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.bundles import require_subscription_ui, subscription_ui_enabled, subscription_url
from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.keyboards.admin_bundles import (
    MODE_SYNC,
    admin_bundles_back_keyboard,
    admin_bundles_confirm_keyboard,
    admin_bundles_panel_keyboard,
    subscription_off_confirm_keyboard,
    subscription_off_keyboard,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import PROGRESS_EDIT_INTERVAL_SECONDS as PROGRESS_INTERVAL, working
from bot.progress import ProgressMessage, Timer, current_timer, steps_of
from bot.stored_message import StoredMessage
from bot.totp_gate import require_totp
from bot.wizard_start import run_title
from bot.wizard_views import mode_title, run_view
from i18n import t
from services.errors import ServiceError
from services.key_bundles import ReconcileOutcome, ReconcileResult, ReconcileSummary
from services.key_templates import MEMBERS
from services.key_titles import member_title
from services.subscription_switch import MODE as SWITCH_MODE
from services.subscription_switch import SubscriptionSwitchService
from services.tracked_ops import TrackedOp
from services.wizard import WizardService
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)

# bot/progress.py's interval (one edit per message per 3 s), kept importable here.
PROGRESS_EDIT_INTERVAL_SECONDS = PROGRESS_INTERVAL
# Entries per skipped/failed list in a plan or report; the rest are counted.
_LIST_LIMIT = 15
# How long bot shutdown waits for a run to finish the bundle it is on. One bundle
# is a handful of Xray applies; this stays under systemd's default 90 s stop
# timeout so the wait ends before the unit is killed.
SHUTDOWN_TIMEOUT_SECONDS = 60.0


# The one bulk run as services/tracked_ops.py stores it: its data says which one.
BULK_OP = "aio_run"
BULK_TARGET = "bulk"


class ReconcileRunner:
    """Holds the one bulk run of this process.

    The strong reference also keeps the task from being garbage-collected
    mid-run (asyncio keeps only weak references to tasks). :meth:`shutdown` is
    called by ``main.py`` before the database and the bot session close.
    """

    def __init__(self) -> None:
        self._task: asyncio.Task[None] | None = None
        self._stop = False

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def task(self) -> asyncio.Task[None] | None:
        return self._task

    def start(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        self._stop = False
        task = asyncio.create_task(coro)
        self._task = task
        return task

    def stop_requested(self) -> bool:
        return self._stop

    async def shutdown(self, timeout: float = SHUTDOWN_TIMEOUT_SECONDS) -> None:
        """Let a running bulk run finish its current bundle, then stop it.

        The run checks the stop flag only between bundles, so the bundle it is
        on completes — or rolls back — against a still-open database and live
        backends. Cancelling it instead could interrupt a create between the
        backend apply and the attach. Only past *timeout* is the task cancelled,
        as a last resort before the process is killed anyway.
        """
        task = self._task
        if task is None or task.done():
            return
        self._stop = True
        logger.info("Stopping the All-in-One bulk reconcile after its current bundle")
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except TimeoutError:
            logger.critical("All-in-One bulk reconcile did not stop within %.0f s; cancelling it", timeout)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


runner = ReconcileRunner()


# ── handlers ─────────────────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:aio")
async def admin_bundles_panel(callback: CallbackQuery, services: Services) -> None:
    """The section screen: the bulk operation and the way to the templates."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await safe_callback_answer(callback)
        if not subscription_ui_enabled(services):
            await safe_edit_message_text(callback.message, t("sub_off_title"), reply_markup=subscription_off_keyboard())
            return
        published = subscription_published(services)
        text = t("aio_panel_title") if published else f"{t('sub_unpublished')}\n\n{t('aio_panel_title')}"
        await safe_edit_message_text(callback.message, text, reply_markup=admin_bundles_panel_keyboard(published=published))
    except Exception as exc:
        await answer_callback_error(callback, exc)


def subscription_published(services: Services) -> bool:
    """The endpoint has a public port and a name (bot/bundles.py ``subscription_url``)."""
    return subscription_url(services.settings, "x") is not None


def _switch_parts(services: Services) -> tuple[SubscriptionSwitchService, WizardService]:
    if services.subscription_switch is None or services.wizard is None:
        raise ServiceError("мастер не подключён", key="wizard_unavailable")
    return services.subscription_switch, services.wizard


async def _switch_busy(callback: CallbackQuery, services: Services) -> bool:
    """Another run of the wizard goes, or the bulk one: it writes through the bot, and the
    switch restarts the bot."""
    active = await _switch_parts(services)[1].active()
    if active is None and not runner.running:
        return False
    text = t("aio_already_running") if active is None else t("wizard_already_running", id=active.id, mode=mode_title(active.mode))
    await safe_callback_answer(callback, text, show_alert=True)
    return True


async def _switch(callback: CallbackQuery, services: Services, *, on: bool) -> None:
    """A run of the wizard's «subscription» on the message the button stands under."""
    switch, wizard = _switch_parts(services)
    message = cast(Message, callback.message)
    async with wizard.exclusive():
        # Off: the relays are told first, over SSH.
        async with working(message, run_title(SWITCH_MODE), t("wizard_step_launch" if on else "sub_off_step_relays")):
            run = await switch.start(callback.from_user.id, on, chat_id=message.chat.id, message_id=message.message_id)
        await safe_callback_answer(callback, t("wizard_started", id=run.id))
        text, markup = run_view(run, await wizard.snapshot(run.id))
        await safe_edit_message_text(message, text, reply_markup=markup)


@router.callback_query(F.data == "admin:aio:on")
async def subscription_on(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Включить подписку»: the plan — what is missing, or what will be done."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        if await _switch_busy(callback, services):
            return
        await state.clear()
        await _switch(callback, services, on=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:aio:off")
async def subscription_off(callback: CallbackQuery, services: Services) -> None:
    """«⏹ Выключить подписку»: what stops working, before anything does."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        require_subscription_ui(services)
        count = await _switch_parts(services)[0].given_out(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("sub_off_confirm", count=count), reply_markup=subscription_off_confirm_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:aio:off:yes")
async def subscription_off_run(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The run that switches it off (TOTP)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        require_subscription_ui(services)
        if await _switch_busy(callback, services):
            return
        if not await require_totp(callback, state, services, action="wizard_subscription"):
            return
        await _switch(callback, services, on=False)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"admin:aio:plan:basic", "admin:aio:run:basic"}))
async def admin_bundles_removed(callback: CallbackQuery, services: Services) -> None:
    """The former «Перевести все подписки в базовый вид», still in the chat history: moving
    subscriptions is «🧩 Шаблоны» now. Nothing is planned or written."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        await safe_callback_answer(callback, t("aio_basic_removed"), show_alert=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == f"admin:aio:plan:{MODE_SYNC}")
async def admin_bundles_plan(callback: CallbackQuery, services: Services) -> None:
    """Dry-run every active bundle and show what the operation would change."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        require_subscription_ui(services)
        if runner.running:
            await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
            return
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return

    await safe_callback_answer(callback)
    try:
        async with planning(callback.message, t("aio_mode_top")) as on_progress:
            summary = await services.key_bundles.reconcile_all(
                actor_user_id=callback.from_user.id, dry_run=True, on_progress=on_progress
            )
    except Exception as exc:
        logger.warning("All-in-one reconcile dry run failed", exc_info=True)
        await safe_edit_message_text(
            callback.message,
            t("aio_failed", title=t("aio_mode_top"), error=h(service_error_text(exc))),
            reply_markup=admin_bundles_back_keyboard(),
        )
        return
    has_changes = bool(summary.with_outcome(ReconcileOutcome.PLANNED))
    await safe_edit_message_text(
        callback.message,
        aio_plan_text(summary),
        reply_markup=admin_bundles_confirm_keyboard() if has_changes else admin_bundles_back_keyboard(),
    )


@router.callback_query(F.data == f"admin:aio:run:{MODE_SYNC}")
async def admin_bundles_run(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Start the confirmed bulk run in the background and return at once. Dangerous
    (TOTP): it creates or deletes members in EVERY active subscription."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        require_subscription_ui(services)
        if not await require_totp(callback, state, services, action="bundles_reconcile"):
            return
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    # The check and the start have no await between them, so a double tap
    # cannot start two runs.
    if runner.running:
        await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
        return
    runner.start(run_reconcile(services, StoredMessage(callback.message), callback.from_user.id))
    await safe_callback_answer(callback, t("aio_started"))


# ── the background run ───────────────────────────────────────────────────────


class ProgressReporter:
    """A reconcile's progress message (bot/progress.py): «Проверка (dry run)» ✅,
    «Применение» with N of M subscriptions (and its percentage), «Отчёт».

    Called with (done, total) after every bundle; edits at most once per *interval*
    (the animation between bundles too, through :meth:`run`).
    """

    def __init__(
        self,
        message: Message | InaccessibleMessage | None,
        title: str,
        *,
        interval: float = PROGRESS_EDIT_INTERVAL_SECONDS,
        timer: Timer | None = None,
        screen: StoredMessage | None = None,
    ) -> None:
        self.view = ProgressMessage(
            message, f"<b>{h(title)}</b>",
            steps_of(reconcile_steps(), plan="ok"), interval=interval, timer=timer or current_timer(),
            edit=screen.edit if screen is not None else None, frame=screen.frame if screen is not None else None,
        )

    @property
    def edits(self) -> int:
        return self.view.edits

    async def start(self) -> None:
        self.view.start("apply")
        await self.view.open()

    async def __call__(self, done: int, total: int) -> None:
        self.view.set("apply", "run", done=done, total=total)
        await self.view.push()

    async def finish(self, report: str, markup: InlineKeyboardMarkup | None, *, ok: bool = True) -> None:
        if ok:
            self.view.complete()
        else:
            self.view.fail_running()
        await self.view.finish(report, markup)


@contextlib.asynccontextmanager
async def planning(message: Any, title: str) -> AsyncIterator[Callable[[int, int], Awaitable[None]]]:
    """The dry run behind a plan screen (*title*: HTML), its subscriptions counted: yields the
    service's ``on_progress``. The caller writes the plan or the error in the same message."""
    async with working(message, f"<b>{title}</b>", [("plan", t("aio_step_plan"))], handled=(Exception,)) as view:

        async def on_progress(done: int, total: int) -> None:
            view.stage("plan", done, total)

        yield on_progress


def reconcile_steps() -> list[tuple[str, str]]:
    return [("plan", t("aio_step_plan")), ("apply", t("aio_step_apply")), ("report", t("aio_step_report"))]


def reconcile_plan_steps_text() -> str:
    """The steps under a plan screen (all ⚪): what «Выполнить» will run."""
    from bot.progress import render_steps

    return render_steps(t("aio_steps_title"), steps_of(reconcile_steps(), plan="ok"))


async def _keep_run(services: Services, screen: StoredMessage, actor_user_id: int, data: dict[str, Any]) -> None:
    """Store the run for a restart, pointing at *screen* wherever it moves."""
    ops = getattr(services, "tracked_ops", None)
    if ops is None:
        return
    started = int(time.time())

    async def store() -> None:
        await ops.put(TrackedOp(kind=BULK_OP, target=BULK_TARGET, started_at=started, initiator=actor_user_id,
                                chat_id=screen.chat_id, message_id=screen.message_id, data=data))

    screen.on_move = store
    await store()


async def drop_run(services: Services) -> None:
    ops = getattr(services, "tracked_ops", None)
    if ops is not None:
        await ops.drop(BULK_OP, BULK_TARGET)


async def note_run(services: Services, data: dict[str, Any], **more: Any) -> None:
    """Add *more* to the stored run's *data* (the one given to :func:`run_bulk`)."""
    data.update(more)
    ops = getattr(services, "tracked_ops", None)
    if ops is not None:
        await ops.annotate(BULK_OP, BULK_TARGET, more)


class BulkResult(Protocol):
    """What a bulk run answers: its report's data, with what a stopping bot left undone."""

    @property
    def remaining(self) -> int: ...


async def run_bulk[Result: BulkResult](
    services: Services,
    screen: StoredMessage,
    actor_user_id: int,
    data: dict[str, Any],
    title: str,
    work: Callable[[ProgressReporter], Awaitable[Result]],
    result: Callable[[Result], Awaitable[tuple[str, InlineKeyboardMarkup]]],
    back: InlineKeyboardMarkup,
    *,
    timer: Timer | None = None,
    paused: str = "aio_report_paused",
) -> None:
    """A confirmed bulk run (plain *title*): progress while it goes, *result*'s report when it is done.

    *data* is what a restarted bot needs to start *work* again: every operation run here
    does only what is left when it is repeated. A bot that is stopping leaves the run
    stored and says so; a run that ended, well or not, is forgotten.

    Never raises — a background task's exception would only surface as an
    «exception was never retrieved» log line; the admin gets the error instead.
    """
    progress = ProgressReporter(screen.message, title, timer=timer, screen=screen)
    try:
        await _keep_run(services, screen, actor_user_id, data)
        await progress.start()
        summary = await progress.view.run(work(progress))
        if summary.remaining and getattr(services, "tracked_ops", None) is not None:
            await progress.view.finish(t(paused, remaining=summary.remaining), None)
            return
        text, markup = await result(summary)
        await drop_run(services)
        await progress.finish(text, markup)
    except Exception as exc:
        logger.exception("Bulk run failed: %s", data.get("what"))
        with contextlib.suppress(Exception):
            await drop_run(services)
        await progress.finish(t("aio_failed", title=h(title), error=h(service_error_text(exc))), back, ok=False)


async def run_reconcile(
    services: Services, screen: StoredMessage, actor_user_id: int, *, timer: Timer | None = None
) -> None:
    """The synchronisation with the current settings, confirmed."""

    async def work(progress: ProgressReporter) -> ReconcileSummary:
        return await services.key_bundles.reconcile_all(
            actor_user_id=actor_user_id, on_progress=progress, should_stop=runner.stop_requested)

    async def result(summary: ReconcileSummary) -> tuple[str, InlineKeyboardMarkup]:
        return reconcile_report_text(t("aio_mode_top"), summary), admin_bundles_back_keyboard()

    await run_bulk(services, screen, actor_user_id, {"what": "sync"}, t("aio_mode_top"), work, result,
                   admin_bundles_back_keyboard(), timer=timer)


# ── text ─────────────────────────────────────────────────────────────────────


def aio_plan_text(summary: ReconcileSummary) -> str:
    """The plan screen: what a confirmed run would do, from a dry run."""
    planned = summary.with_outcome(ReconcileOutcome.PLANNED)
    skipped = summary.with_outcome(ReconcileOutcome.SKIPPED)
    parts = [
        t(
            "aio_plan_header",
            title=t("aio_mode_top"),
            total=len(summary.results),
            planned=len(planned),
            create=summary.keys_to_create,
            delete=summary.keys_to_delete,
            kinds=summary.kind_changes,
            noop=len(summary.with_outcome(ReconcileOutcome.NOOP)),
            skipped=len(skipped),
        )
    ]
    parts.extend(lost_members_block(summary))
    parts.extend(reconcile_issue_blocks(summary))
    if planned:
        parts.append(t("aio_plan_note_top"))
        parts.append(reconcile_plan_steps_text())
    else:
        parts.append(t("aio_plan_nothing"))
    return "\n\n".join(parts)


def lost_members_block(summary: ReconcileSummary) -> list[str]:
    """«⚠️ Ключи пропадут из подписок»: which protocols of which servers a planned run takes
    away, each with the number of subscriptions — nothing when it only adds."""
    lost: dict[str, dict[str, int]] = {}
    for result in summary.with_outcome(ReconcileOutcome.PLANNED):
        # A key both removed and created is only made anew.
        for name in sorted({*result.to_delete} - {*result.to_create}):
            member, _, relay = name.partition("_relay_")
            members = lost.setdefault(relay, {})
            members[member] = members.get(member, 0) + 1
    if not lost:
        return []
    lines = []
    for relay, members in sorted(lost.items()):  # main ('') first
        shown = ", ".join(
            f"{h(member_title(member))} ({count})"
            for member, count in sorted(members.items(), key=lambda item: MEMBERS.index(item[0]) if item[0] in MEMBERS else 99)
        )
        lines.append(f"• {t('aio_lost_relay', relay=h(relay)) if relay else t('aio_lost_main')}: {shown}")
    return [_list_block("aio_lost_title", lines)]


def reconcile_issue_blocks(summary: ReconcileSummary) -> list[str]:
    """The «Пропущены» (with reasons) and «Ошибки» blocks of a plan or a report.

    Shared with the relay card's scoped runs (bot/handlers/admin_relays.py), so a
    skipped or failed bundle reads the same in both sections.
    """
    skipped = summary.with_outcome(ReconcileOutcome.SKIPPED)
    failed = summary.with_outcome(ReconcileOutcome.FAILED, ReconcileOutcome.PARTIAL)
    blocks: list[str] = []
    if skipped:
        blocks.append(_list_block("aio_skipped_title", [_skip_line(result) for result in skipped]))
    if failed:
        blocks.append(_list_block("aio_failed_title", [_failure_line(result) for result in failed]))
    return blocks


def reconcile_report_text(title: str, summary: ReconcileSummary) -> str:
    """The final report of a bulk run titled *title*: ok / skipped / errors / stop."""
    applied = summary.with_outcome(ReconcileOutcome.APPLIED)
    skipped = summary.with_outcome(ReconcileOutcome.SKIPPED)
    failed = summary.with_outcome(ReconcileOutcome.FAILED, ReconcileOutcome.PARTIAL)
    parts = [
        t(
            "aio_report_header",
            title=title,
            total=len(summary.results),
            applied=len(applied),
            created=summary.keys_created,
            deleted=summary.keys_deleted,
            noop=len(summary.with_outcome(ReconcileOutcome.NOOP)),
            skipped=len(skipped),
            failed=len(failed),
        )
    ]
    parts.extend(reconcile_issue_blocks(summary))
    if summary.remaining:
        parts.append(t("aio_report_stopped", remaining=summary.remaining))
    if failed or summary.remaining:
        parts.append(t("aio_report_retry_hint"))
    return "\n\n".join(parts)


def _list_block(title_key: str, lines: list[str]) -> str:
    shown = lines[:_LIST_LIMIT]
    if len(lines) > _LIST_LIMIT:
        shown.append(t("aio_list_more", count=len(lines) - _LIST_LIMIT))
    return "\n".join([t(title_key), *shown])


def _bundle_label(result: ReconcileResult) -> str:
    return h(t("bundle_title", id=result.display_no))


def _skip_line(result: ReconcileResult) -> str:
    reason = t(f"aio_reason_{result.skip_reason.value}") if result.skip_reason else "?"
    details = f" ({h(', '.join(result.anomalies))})" if result.anomalies else ""
    return f"• {_bundle_label(result)} — {reason}{details}"


def _failure_line(result: ReconcileResult) -> str:
    error = h(service_error_text(result.error)) if result.error is not None else ""
    if result.outcome is ReconcileOutcome.PARTIAL:
        state = t("aio_state_partial", done=len(result.deleted_key_ids), total=len(result.to_delete))
    elif result.rollback_failed_key_ids:
        ids = ", ".join(f"#{key_id}" for key_id in result.rollback_failed_key_ids)
        state = t("aio_state_rollback_failed", ids=ids)
    else:
        state = t("aio_state_failed")
    return f"• {_bundle_label(result)} — {state}" + (f": {error}" if error else "")
