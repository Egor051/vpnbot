"""«🖥 Серверы» (``srv:*``): what the bot hands out through the main server and each relay
(services/servers.py, docs/servers.md). SUPERADMIN only: every handler checks it, the
service again; a change asks for the TOTP code first.

A button carries the value it sets, so a button pressed twice, or from an old message,
sets what it says. Closing, giving a server's keys to the subscriptions and telling the
owners of revoked keys are the bulk runs of bot/handlers/admin_bundles.py: one at a time,
in the background, going on after the bot's restart (:func:`resume_server_run`).

The buttons this section replaced («в подписках», «в базовых» of a relay and of the main
server) are still in the chat history: they open the server's page and change nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from bot.availability import current_availability
from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.admin_bundles import (
    ProgressReporter,
    note_run,
    planning,
    reconcile_issue_blocks,
    reconcile_plan_steps_text,
    reconcile_report_text,
    run_bulk,
    runner,
)
from bot.handlers.common import answer_callback_error, show_callback_error
from bot.keyboards.servers import (
    add_confirm_keyboard,
    close_confirm_keyboard,
    close_report_keyboard,
    close_scope_keyboard,
    hide_keyboard,
    notice_confirm_keyboard,
    replacement_keyboard,
    server_back_keyboard,
    server_keyboard,
    server_saved_keyboard,
    servers_keyboard,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import Timer
from bot.servers import (
    close_plan_text,
    close_report_text,
    notice_text,
    server_text,
    server_title_html,
    servers_text,
)
from bot.stored_message import StoredMessage
from bot.totp_gate import require_totp
from i18n import t, use_locale
from repositories.relays import MAIN_SERVER_ID
from services.errors import InvalidOperation
from services.key_bundles import ReconcileOutcome, ReconcileSummary, ServerMembersAction
from services.servers import CloseReport, ServerService
from services.tracked_ops import TrackedOp

router = Router()

_ID = r":\d{1,18}"
# Telegram allows about 30 messages a second to different chats; the rest is the bot's.
NOTICE_PAUSE_SECONDS = 0.05
RUN_CLOSE, RUN_ADD, RUN_NOTICE = "server_close", "server_add", "server_notice"
SERVER_RUNS = frozenset({RUN_CLOSE, RUN_ADD, RUN_NOTICE})


def _subscriptions(services: Services) -> bool:
    return bool(services.settings.subscription_enabled)


def _service(services: Services) -> ServerService:
    if services.servers is None:
        raise InvalidOperation("no such server", key="srv_err_gone")
    return services.servers


async def _guard(callback: CallbackQuery, services: Services) -> tuple[int, list[str]] | None:
    """The actor and the parts of the callback, or None when there is nothing to answer."""
    if callback.from_user is None or callback.message is None or callback.data is None:
        return None
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return None
    await require_superadmin(services, callback.from_user.id)
    return callback.from_user.id, callback.data.split(":")


async def _page(callback: CallbackQuery, services: Services, actor: int, server_id: int, notice: str | None = None) -> None:
    view = await _service(services).view(actor, server_id)
    await safe_edit_message_text(
        callback.message, server_text(view, await current_availability(services), notice),
        reply_markup=server_keyboard(view, subscriptions=_subscriptions(services)),
    )


# ── screens ──────────────────────────────────────────────────────────────────


@router.callback_query(F.data == "srv:menu")
async def servers_menu(callback: CallbackQuery, services: Services) -> None:
    try:
        if (who := await _guard(callback, services)) is None:
            return
        views = await _service(services).servers(who[0])
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, servers_text(views), reply_markup=servers_keyboard(views, subscriptions=_subscriptions(services)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^srv:s{_ID}$"))
async def server_page(callback: CallbackQuery, services: Services) -> None:
    try:
        if (who := await _guard(callback, services)) is None:
            return
        await _page(callback, services, who[0], int(who[1][2]))
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(
    F.data.regexp(rf"^admin:relay{_ID}:(subs:(add|rm)(:run)?|toggle:subs(:ok)?|basic(:off)?)$")
    | (F.data == "admin:relays:mainbasic")
)
async def server_old_button(callback: CallbackQuery, services: Services) -> None:
    """A button this section replaced: the server's page, nothing planned or written."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        actor, parts = who
        server_id = MAIN_SERVER_ID if parts[1] == "relays" else int(parts[2])
        await _page(callback, services, actor, server_id, t("srv_moved"))
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^srv:hide{_ID}$"))
async def server_hide_list(callback: CallbackQuery, services: Services) -> None:
    """In which templates the server is hidden."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        await _hide_list(callback, services, who[0], int(who[1][2]))
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _hide_list(callback: CallbackQuery, services: Services, actor: int, server_id: int) -> None:
    svc = _service(services)
    server = (await svc.view(actor, server_id)).server
    await safe_edit_message_text(
        callback.message, t("srv_hide_title", title=server_title_html(server)),
        reply_markup=hide_keyboard(server_id, await svc.templates_of(actor), server.policy.hidden))


# ── the switches ─────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(rf"^srv:subs{_ID}:(on|off)$"))
async def server_subs(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="server_rules"):
            return
        actor, parts = who
        server_id, on = int(parts[2]), parts[3] == "on"
        await _service(services).set_subs(actor, server_id, on)
        await safe_callback_answer(callback, t("srv_saved"))
        if on:
            await _offer_keys(callback, services, actor, server_id, "srv_subs_now_on")
        else:
            await _page(callback, services, actor, server_id, t("srv_subs_now_off"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _offer_keys(callback: CallbackQuery, services: Services, actor: int, server_id: int, key: str) -> None:
    """The server hands out again: give its keys to the subscriptions that have none."""
    server = (await _service(services).view(actor, server_id)).server
    if not _subscriptions(services) or not server.enabled or not server.policy.in_subscriptions:
        await _page(callback, services, actor, server_id, t(key, title=server_title_html(server)))
        return
    await safe_edit_message_text(
        callback.message, f"{t(key, title=server_title_html(server))}\n\n{t('srv_offer_keys')}",
        reply_markup=server_saved_keyboard(server_id))


@router.callback_query(F.data.regexp(rf"^srv:hid{_ID}{_ID}:[01]$"))
async def server_hidden(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="server_rules"):
            return
        actor, parts = who
        await _service(services).set_hidden(actor, int(parts[2]), int(parts[3]), parts[4] == "1")
        await safe_callback_answer(callback, t("srv_saved"))
        await _hide_list(callback, services, actor, int(parts[2]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^srv:who{_ID}:[a-z]{{1,16}}$"))
async def server_singles(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Who gets single keys through the server."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="server_rules"):
            return
        actor, parts = who
        await _service(services).set_singles(actor, int(parts[2]), parts[3])
        await safe_callback_answer(callback, t("srv_saved"))
        await _page(callback, services, actor, int(parts[2]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^srv:pr{_ID}:[a-z0-9]{{1,16}}:(on|off)$"))
async def server_protocol(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="server_rules"):
            return
        actor, parts = who
        await _service(services).set_protocol(actor, int(parts[2]), parts[3], parts[4] == "on")
        await safe_callback_answer(callback, t("srv_saved"))
        await _page(callback, services, actor, int(parts[2]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── closing and opening ──────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(rf"^srv:close{_ID}$"))
async def server_close_scope(callback: CallbackQuery, services: Services) -> None:
    """«🚫 Закрыть сервер…»: what of it."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        server = (await _service(services).view(who[0], int(who[1][2]))).server
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, t("srv_close_scope_title", title=server_title_html(server)),
            reply_markup=close_scope_keyboard(server.id, server.policy.closed, subscriptions=_subscriptions(services)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^srv:cl{_ID}:[a-z]{{1,16}}$"))
async def server_close_plan(callback: CallbackQuery, services: Services) -> None:
    """The plan of the closing: how much, whose, who is left without access."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        actor, parts = who
        server_id, scope = int(parts[2]), parts[3]
        if runner.running:
            await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
            return
        svc = _service(services)
        server = (await svc.view(actor, server_id)).server  # gone: said at once
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    try:
        async with planning(callback.message, server_title_html(server)) as on_progress:
            plan = await svc.close_plan(actor, server_id, scope, on_progress=on_progress)
        await safe_edit_message_text(
            callback.message, close_plan_text(plan), reply_markup=close_confirm_keyboard(server_id, scope))
    except Exception as exc:
        await show_callback_error(callback, exc, server_back_keyboard(server_id))


@router.callback_query(F.data.regexp(rf"^srv:clgo{_ID}:[a-z]{{1,16}}$"))
async def server_close_run(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Confirmed: stop handing out, then revoke, in the background. Dangerous (TOTP)."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="server_close"):
            return
        actor, parts = who
        server = (await _service(services).view(actor, int(parts[2]))).server
        await _start(callback, run_server_close(services, StoredMessage(callback.message), actor, server.id, parts[3]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^srv:open{_ID}$"))
async def server_open(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """«▶️ Открыть снова»: handing out as before the closing; the keys are offered next."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="server_rules"):
            return
        if runner.running:  # it may be revoking this very server's keys
            await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
            return
        actor, server_id = who[0], int(who[1][2])
        await _service(services).reopen(actor, server_id)
        await safe_callback_answer(callback, t("srv_saved"))
        await _offer_keys(callback, services, actor, server_id, "srv_opened")
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the keys of the server in the subscriptions ──────────────────────────────


@router.callback_query(F.data.regexp(rf"^srv:add{_ID}$"))
async def server_add_plan(callback: CallbackQuery, services: Services) -> None:
    """«Добавить ключи в подписки»: the plan, nothing written."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        actor, server_id = who[0], int(who[1][2])
        if runner.running:
            await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
            return
        server = (await _service(services).view(actor, server_id)).server
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    try:
        async with planning(callback.message, server_title_html(server)) as on_progress:
            summary = await services.key_bundles.reconcile_server_members(
                server.name, ServerMembersAction.ADD, actor_user_id=actor, dry_run=True, on_progress=on_progress)
    except Exception as exc:
        await show_callback_error(callback, exc, server_back_keyboard(server_id))
        return
    planned = summary.with_outcome(ReconcileOutcome.PLANNED)
    parts = [t(
        "srv_add_plan", title=server_title_html(server), total=len(summary.results), planned=len(planned),
        create=summary.keys_to_create, noop=len(summary.with_outcome(ReconcileOutcome.NOOP)),
        skipped=len(summary.with_outcome(ReconcileOutcome.SKIPPED)),
    )]
    if summary.keys_to_delete:
        parts.append(t("srv_add_cleanup", count=summary.keys_to_delete))
    parts.extend(reconcile_issue_blocks(summary))
    parts.append(f"{t('srv_add_note')}\n\n{reconcile_plan_steps_text()}" if planned else t("aio_plan_nothing"))
    await safe_edit_message_text(
        callback.message, "\n\n".join(parts),
        reply_markup=add_confirm_keyboard(server_id) if planned else server_back_keyboard(server_id))


@router.callback_query(F.data.regexp(rf"^srv:addgo{_ID}$"))
async def server_add_run(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="bundles_reconcile"):
            return
        server = (await _service(services).view(who[0], int(who[1][2]))).server
        await _start(callback, run_server_add(services, StoredMessage(callback.message), who[0], server.id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the notice to the owners of the revoked single keys ──────────────────────


@router.callback_query(F.data.regexp(rf"^srv:nt{_ID}$"))
async def server_notice_plan(callback: CallbackQuery, services: Services) -> None:
    """Who is told and what: the first of the messages as it will be."""
    try:
        if (who := await _guard(callback, services)) is None:
            return
        server, people = await _service(services).notice(who[0], int(who[1][2]))
        with use_locale(people[0].user.language):
            sample = notice_text(server, people[0])
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, t("srv_notice_plan", title=server_title_html(server), count=len(people), text=sample),
            reply_markup=notice_confirm_keyboard(server.id, len(people)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^srv:ntgo{_ID}$"))
async def server_notice_run(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        if (who := await _guard(callback, services)) is None:
            return
        if not await require_totp(callback, state, services, action="broadcast"):
            return
        server, _people = await _service(services).notice(who[0], int(who[1][2]))
        await _start(callback, run_server_notice(
            callback.bot, services, StoredMessage(callback.message), who[0], server.id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the background runs ──────────────────────────────────────────────────────


async def _start(callback: CallbackQuery, run: Coroutine[Any, Any, None]) -> None:
    # No await between the check and the start: a double tap cannot start two runs.
    if runner.running:
        run.close()
        await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
        return
    runner.start(run)
    await safe_callback_answer(callback, t("aio_started"))


async def run_server_close(
    services: Services, screen: StoredMessage, actor: int, server_id: int, scope: str, *, timer: Timer | None = None
) -> None:
    svc = _service(services)

    async def work(progress: ProgressReporter) -> CloseReport:
        await svc.close(actor, server_id, scope)
        return await svc.run_close(actor, server_id, on_progress=progress, should_stop=runner.stop_requested)

    async def result(report: CloseReport) -> tuple[str, InlineKeyboardMarkup]:
        view = await svc.view(actor, server_id)
        unfinished = bool(report.failed) or (report.bundles is not None and bool(
            report.bundles.with_outcome(ReconcileOutcome.FAILED, ReconcileOutcome.PARTIAL)))
        return close_report_text(view, report), close_report_keyboard(
            server_id, view.server.policy.closed, retry=unfinished or bool(report.remaining), notice=view.to_notify)

    await run_bulk(services, screen, actor, {"what": RUN_CLOSE, "server": server_id, "scope": scope}, t("srv_close_run"),
                   work, result, server_back_keyboard(server_id), timer=timer, paused="srv_paused")


async def run_server_add(
    services: Services, screen: StoredMessage, actor: int, server_id: int, *, timer: Timer | None = None
) -> None:
    title = t("srv_add_run")

    async def work(progress: ProgressReporter) -> ReconcileSummary:
        server = (await _service(services).view(actor, server_id)).server
        return await services.key_bundles.reconcile_server_members(
            server.name, ServerMembersAction.ADD, actor_user_id=actor, on_progress=progress,
            should_stop=runner.stop_requested)

    async def result(summary: ReconcileSummary) -> tuple[str, InlineKeyboardMarkup]:
        return reconcile_report_text(title, summary), server_back_keyboard(server_id)

    await run_bulk(services, screen, actor, {"what": RUN_ADD, "server": server_id}, title, work, result,
                   server_back_keyboard(server_id), timer=timer)


@dataclass(frozen=True, slots=True)
class NoticeReport:
    sent: int
    failed: int
    remaining: int = 0


async def run_server_notice(
    bot: Any, services: Services, screen: StoredMessage, actor: int, server_id: int, *, after: int | None = None,
    timer: Timer | None = None,
) -> None:
    """Tell everybody once. Who comes next is stored before the message is sent, so a bot
    that restarted (*after*: whom it was on) never writes to anybody twice."""
    svc = _service(services)
    data = {"what": RUN_NOTICE, "server": server_id, "after": after or 0}

    async def work(progress: ProgressReporter) -> NoticeReport:
        people = await svc.continue_notice(actor, server_id, after) if after is not None else await svc.begin_notice(
            actor, server_id)
        server = (await svc.view(actor, server_id)).server
        sent = 0
        for index, to in enumerate(people):
            if runner.stop_requested():
                return NoticeReport(sent, index - sent, len(people) - index)
            await note_run(services, data, after=to.user.telegram_user_id)
            with use_locale(to.user.language):
                text, markup = notice_text(server, to), replacement_keyboard()
            ok, _error = await services.announcements.send_notice(bot, to.user.telegram_user_id, text, markup)
            sent += ok
            await progress(index + 1, len(people))
            await asyncio.sleep(NOTICE_PAUSE_SECONDS)
        return NoticeReport(sent, len(people) - sent)

    async def result(report: NoticeReport) -> tuple[str, InlineKeyboardMarkup]:
        return t("srv_notice_report", sent=report.sent, failed=report.failed), server_back_keyboard(server_id)

    await run_bulk(services, screen, actor, data, t("srv_notice_run"), work, result, server_back_keyboard(server_id),
                   timer=timer, paused="srv_paused")


def resume_server_run(bot: Any, services: Services, screen: StoredMessage, op: TrackedOp) -> Coroutine[Any, Any, None]:
    """The stored run of this section, going on after the bot's restart
    (bot/handlers/admin_key_templates.resume_bulk_run). ValueError: its data is not ours."""
    try:
        server_id = int(op.data["server"])
        if op.data["what"] == RUN_CLOSE:
            return run_server_close(services, screen, op.initiator, server_id, str(op.data["scope"]))
        if op.data["what"] == RUN_ADD:
            return run_server_add(services, screen, op.initiator, server_id)
        return run_server_notice(bot, services, screen, op.initiator, server_id, after=int(op.data["after"]))
    except (KeyError, TypeError) as exc:
        raise ValueError(f"a stored run of a server without {exc}") from exc
