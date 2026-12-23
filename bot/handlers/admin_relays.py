"""Admin panel → «🛰 Relay» — the ONE relay screen (the wizard's «🛰 Relay» opens it too).

Every relay is listed here, whoever set it up; its page has the common actions
(on/off, «Добавить в подписки» / «Убрать из подписок», «👁 в базовых»,
rename = the label, the links' host, source IPs, note, check, delete) and a block
about how it is managed: its agent (status, update, ports/target, disconnect) or —
for a relay set up by hand — «🔗 Подключить агент (ключи не меняются)». «Добавить
relay» is the only way to create one: a name, the public host for links and a
pairing code (services/relays.py). A new relay starts OUT of subscriptions.
Completing a pairing is two steps: the relay's SSH address → its host key's
fingerprint, to compare with the one ``install.sh --relay`` printed → «✅ Совпадает»
(the hello, the checks, the key pinned) or «❌ Нет» (the pairing cancelled, no key kept).

«в подписках» acts on every issued subscription at once: adding a relay creates
its members in every active bundle, removing it deletes them — a dry run and a
plan screen first, then a background run with progress on the shared All-in-One
runner (bot/handlers/admin_bundles.py: one bulk run per process). «👁 в базовых»
(per relay, and for the main server on the list) only filters what BASIC
subscriptions serve; nothing about keys changes.

SUPERADMIN only — every handler checks it and the service checks it again. Every
change is a dangerous action: the TOTP gate (bot/totp_gate.py) asks first when the
superadmin has TOTP on, and a step that waits for typed input checks the elevation
again before it acts. A relay is addressed by its ``id`` in callback data, a code by
``admin:rpair:<id>``; a callback about something gone gets a short alert and the
fresh list. Buttons of the two former sections still sitting in the chat history
(``wrl:*`` of «Мастер → Relay», the old manual «Добавить relay» steps) lead to this
screen, never to an error.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot import nav
from bot.container import Services
from bot.deploy_views import deploy_failure_text, deploy_warnings_text
from bot.fsm.states import AdminFallbackStates, AdminRelayStates
from bot.guards import require_superadmin
from bot.handlers.admin_bundles import (
    ProgressReporter,
    reconcile_issue_blocks,
    reconcile_plan_steps_text,
    reconcile_report_text,
)
from bot.handlers.admin_bundles import runner as bundle_runner
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text, show_callback_error
from bot.keyboards.admin_relays import (
    SUBS_ADD,
    SUBS_REMOVE,
    add_ipv4_keyboard,
    add_name_keyboard,
    host_key_keyboard,
    pairing_keyboard,
    pairing_retry_keyboard,
    relay_back_keyboard,
    relay_cancel_keyboard,
    relay_card_keyboard,
    relay_delete_keyboard,
    relay_detach_keyboard,
    relay_reboot_keyboard,
    relay_ssh_key_done_keyboard,
    relay_subs_confirm_keyboard,
    relay_subs_report_keyboard,
    relay_toggle_confirm_keyboard,
    relay_unreachable_keyboard,
    relays_list_keyboard,
    target_keyboard,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import STATES, ProgressMessage, Timer, steps_of
from bot.schedule_views import conflict_line
from bot.fallback import fallback_state_line
from bot.relay_roles import mode_line
from bot.relays import (
    outcome_text,
    pairing_text,
    reboot_current_text,
    reboot_screen_text,
    relay_card_text,
    relay_delete_text,
    relays_list_text,
)
from bot.totp_gate import Resume, register_resume, require_totp, require_totp_in_place, still_elevated
from config.validators import format_ipv4_networks, ipv4_address
from i18n import t
from models.dto import Relay, RelayPairing
from services.deploy_result import DEPLOY_STEPS, deploy_warnings_from
from services.errors import AccessDenied, InvalidOperation, NotFound, ServiceError
from services.key_bundles import ReconcileOutcome, ReconcileSummary, RelayMembersAction
from services.relay_health import LEVEL_ICONS
from services.relay_operator_keys import parse_operator_key, refusal_reason
from services.relay_pairing import format_ports
from services.relay_reboot import (
    REBOOT_OFFSET_DEFAULT,
    format_next,
    parse_offset,
    reboot_clock,
    reboot_days,
    reboot_status_of,
)
from services.relay_sshd_override import remove_button
from services.service_text import said_params, say, say_sentence, service_text
from services.relays import (
    AGENT_AUTHORIZED_KEY,
    AGENT_REBOOT_OFFSET,
    AGENT_ROLLBACK,
    AGENT_SSHD_OVERRIDE,
    AGENT_UPDATE_STATUS,
    AuthorizedKeyPush,
    IssuedPairing,
    PairingCheckFailed,
    RebootPush,
    RelayDeletionReport,
    RelayDeployDetached,
    RelayUpdateFailed,
    RelayUpdateResult,
    agent_older_than,
    agent_release,
    agent_uninstalled,
    host_is_ipv4,
    parse_relay_host,
)
from utils.display_time import TIME, when
from utils.formatting import code, h
from utils.redact import redact_text

router = Router()
logger = logging.getLogger(__name__)

_EDIT_STATES = {
    "host": AdminRelayStates.edit_host,
    "src": AdminRelayStates.edit_source_ips,
    "label": AdminRelayStates.edit_label,
    "note": AdminRelayStates.edit_note,
}
_RELAY_ACTION = r"^admin:relay:\d+"
# The card's «в подписках» actions → what the bundle service does with the relay.
_SUBS_ACTIONS: dict[str, RelayMembersAction] = {
    SUBS_ADD: RelayMembersAction.ADD,
    SUBS_REMOVE: RelayMembersAction.REMOVE,
}


def _message(callback: CallbackQuery) -> Message:
    """The message a callback sits under (``_guard`` made sure there is one)."""
    return cast(Message, callback.message)


def _relay_id(data: str) -> int:
    """The id in ``admin:relay:<id>[:…]`` (the regexps below guarantee the shape)."""
    return int(data.split(":")[2])


def _pairing_id(data: str) -> int:
    """The id in ``admin:rpair:<id>[:…]``."""
    return int(data.split(":")[2])


async def _leave_relay_wizard(state: FSMContext | None) -> None:
    """Navigating to the list or a page abandons any relay step in progress — the
    fallback mode's typed steps included: «Отмена» of «🛟 Сделать hub» leads to the
    relay's page, and a cancelled origin step must not take the next message."""
    if state is None:
        return
    current = await state.get_state()
    if current is not None and (
        current in AdminRelayStates.__all_states_names__ or current in AdminFallbackStates.__all_states_names__
    ):
        await state.clear()


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _guard_message(message: Message, services: Services) -> bool:
    if message.from_user is None:
        return False
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return False
    await require_superadmin(services, message.from_user.id)
    return True


def _reason(services: Services) -> Any:
    return getattr(services.relay_health, "reason", None)


# ── rendering ─────────────────────────────────────────────────────────────────


async def _list_screen(services: Services, actor_user_id: int, notice: str | None = None) -> tuple[str, Any]:
    overviews = await services.relays.list_overview(actor_user_id)
    pending = await services.relays.pending(actor_user_id)
    main_visible = await services.relays.main_basic_visible(actor_user_id)
    has_server = await services.relays.basic_has_visible_server(actor_user_id)
    probes = {overview.relay.id: services.relay_health.last_probe(overview.relay.id) for overview in overviews}
    fallback = getattr(services, "fallback", None)
    fallback_line = fallback_state_line(await fallback.overview(actor_user_id)) if fallback is not None else None
    roles = getattr(services, "relay_failover", None) is not None
    if roles and overviews:
        # The topology in one line, always: only external relays, or internal ones too.
        fallback_line = "\n".join(filter(None, [mode_line([o.relay for o in overviews]), fallback_line]))
    text = relays_list_text(
        overviews,
        probes,
        pending=pending,
        reason=_reason(services),
        main_basic_visible=main_visible,
        basic_has_server=has_server,
        fallback_line=fallback_line,
    )
    if notice:
        text = f"{notice}\n\n{text}"
    return text, relays_list_keyboard(
        overviews, probes, pending, main_basic_visible=main_visible, fallback=fallback is not None, roles=roles
    )


async def _pending_attach(services: Services, actor_user_id: int, relay: Relay) -> RelayPairing | None:
    if relay.agent is not None:
        return None
    for pairing in await services.relays.pending(actor_user_id):
        if pairing.kind == "attach" and pairing.relay_id == relay.id:
            return pairing
    return None


async def _card_screen(
    services: Services,
    actor_user_id: int,
    relay_id: int,
    notice: str | None = None,
    *,
    suggest_source_ip: str | None = None,
) -> tuple[str, Any]:
    relay, usage = await services.relays.usage(actor_user_id, relay_id)
    pending = await _pending_attach(services, actor_user_id, relay)
    monitor = getattr(services, "relay_hardening", None)
    if monitor is not None:
        # SSH on 22 / no input filter: «довести до нормы?» once (services/relay_hardening.py).
        try:
            await monitor.observe(relay)
        except Exception as exc:  # the card shows anyway
            logger.warning("Relay %s: the hardening alert failed: %s: %s", relay.name, type(exc).__name__, exc)
    text = relay_card_text(
        relay,
        active_keys=usage.active_keys,
        probe=services.relay_health.last_probe(relay.id),
        reason=_reason(services),
        pending_attach=pending,
        route=await services.relays.route_info(relay),
    )
    if notice:
        text = f"{notice}\n\n{text}"
    return text, relay_card_keyboard(
        relay,
        suggest_source_ip=suggest_source_ip,
        pending_attach=pending,
        fallback=getattr(services, "fallback", None) is not None,
    )


async def _edit(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _show_list(callback: CallbackQuery, services: Services, notice: str | None = None) -> None:
    assert callback.from_user is not None
    await _edit(callback, *await _list_screen(services, callback.from_user.id, notice))


async def _show_card(
    callback: CallbackQuery,
    services: Services,
    relay_id: int,
    notice: str | None = None,
    *,
    suggest_source_ip: str | None = None,
) -> None:
    assert callback.from_user is not None
    try:
        screen = await _card_screen(
            services, callback.from_user.id, relay_id, notice, suggest_source_ip=suggest_source_ip
        )
    except NotFound:
        await _show_list(callback, services, t("err_relay_not_found"))
        return
    await _edit(callback, *screen)


async def _relay_gone(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """A callback about a relay (or code) that no longer exists: say so, show the fresh list."""
    await _leave_relay_wizard(state)
    await safe_callback_answer(callback, t("err_relay_not_found"), show_alert=True)
    await _show_list(callback, services)


def _update_notice(result: RelayUpdateResult) -> str:
    """What to tell the admin after an edit."""
    if not result.changed:
        return t("relay_unchanged")
    lines = [t("relay_saved")]
    if result.single_keys_to_reimport is not None:
        lines = [t("relay_host_changed", host=code(result.relay.host), count=result.single_keys_to_reimport)]
        if host_is_ipv4(result.relay.host):
            lines.append(t("relay_host_ipv4_warning"))
    if result.suggest_source_ip:
        lines.append(t("relay_suggest_source_ip", ip=code(result.suggest_source_ip)))
    return "\n\n".join(lines)


def _deletion_notice(report: RelayDeletionReport) -> str:
    label = h(report.relay.label)
    if report.deleted:
        text = t("relay_deleted", label=label, count=len(report.deleted_key_ids))
        if report.relay.agent is not None and not report.uninstalled:
            text = f"{text}\n{t('relay_deleted_record_only')}"
        return text
    if report.failed_key_id is not None:
        error = service_error_text(report.failure) if report.failure is not None else t("internal_error")
        return t(
            "relay_delete_failed",
            label=label,
            deleted=len(report.deleted_key_ids),
            remaining=report.remaining_keys,
            key_id=report.failed_key_id,
            error=h(error),
        )
    text = t("relay_delete_blocked", label=label, remaining=report.remaining_keys)
    if report.uninstalled:
        text = f"{text}\n{t('relay_delete_resume_hint')}"
    return text


def _agent_failure(exc: ServiceError) -> bool:
    """An agent call that did not go through (refused, SSH, timeout, key) — not a
    validation error, a missing relay or a busy one."""
    return not isinstance(exc, (NotFound, InvalidOperation, AccessDenied))


def _retry_text(exc: InvalidOperation) -> str:
    """The rejection with the rejected value HTML-escaped (the reply is HTML and the
    value is whatever the admin typed)."""
    if exc.key:
        return t(exc.key, **{name: h(value) for name, value in said_params(exc.params).items()})
    return h(service_error_text(exc))


async def _retry(message: Message, exc: Exception, cancel_callback: str) -> None:
    """A rejected value: explain it and ask for the same step again."""
    if not isinstance(exc, InvalidOperation):
        raise exc
    await message.answer(
        f"{_retry_text(exc)}\n{t('relay_try_again')}", reply_markup=relay_cancel_keyboard(cancel_callback)
    )


async def _reauth(message: Message, state: FSMContext, relay_id: int | None = None) -> None:
    await state.clear()
    await message.answer(t("relay_reauth"), reply_markup=relay_back_keyboard(relay_id))


# ── list and page ─────────────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:relays")
async def relays_panel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await _leave_relay_wizard(state)
        await safe_callback_answer(callback)
        await _show_list(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r"$"))
async def relay_card(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        await _leave_relay_wizard(state)
        try:
            screen = await _card_screen(services, callback.from_user.id, _relay_id(callback.data))
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback)
        await _edit(callback, *screen)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── toggles, check, source IP offer ───────────────────────────────────────────


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":toggle:enabled(:ok)?$"))
async def relay_toggle(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Switch a relay on/off.

    Switching it OFF while keys ride it takes their links away, so that direction
    asks first (``…:ok`` runs it). Never refused for the BASIC-visibility
    invariant — it is an emergency action; the subscription endpoint fails open
    instead, and the list says so.
    """
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        confirmed = callback.data.endswith(":ok")
        try:
            relay, usage = await services.relays.usage(callback.from_user.id, relay_id)
            if relay.enabled and usage.active_keys > 0 and not confirmed:
                await safe_callback_answer(callback)
                await _edit(
                    callback,
                    t("relay_toggle_enabled_confirm", label=h(relay.label), count=usage.active_keys),
                    relay_toggle_confirm_keyboard(relay_id, "enabled"),
                )
                return
            if not await require_totp(callback, state, services, action="relay_edit"):
                return
            result = await services.relays.update(callback.from_user.id, relay_id, enabled=not relay.enabled)
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback, t("relay_saved_short"))
        await _show_card(callback, services, relay_id, _update_notice(result))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «в подписках»: every issued subscription at once ──────────────────────────


def _subscriptions_on(services: Services) -> bool:
    return bool(getattr(getattr(services, "settings", None), "subscription_enabled", False))


def _subs_title(relay: Relay, action: str) -> str:
    return t(f"relay_subs_title_{action}", label=h(relay.label))


def relay_subs_plan_text(relay: Relay, action: str, summary: ReconcileSummary) -> str:
    """The plan of «Добавить в подписки» / «Убрать из подписок» (from a dry run)."""
    planned = summary.with_outcome(ReconcileOutcome.PLANNED)
    parts = [
        t(
            f"relay_subs_plan_header_{action}",
            title=_subs_title(relay, action),
            total=len(summary.results),
            planned=len(planned),
            create=summary.keys_to_create,
            delete=summary.keys_to_delete,
            noop=len(summary.with_outcome(ReconcileOutcome.NOOP)),
            skipped=len(summary.with_outcome(ReconcileOutcome.SKIPPED)),
        )
    ]
    if action == SUBS_ADD and summary.keys_to_delete:
        parts.append(t("relay_subs_plan_cleanup", count=summary.keys_to_delete))
    parts.extend(reconcile_issue_blocks(summary))
    parts.append(t(f"relay_subs_plan_note_{action}", label=h(relay.label)))
    parts.append(reconcile_plan_steps_text())
    return "\n\n".join(parts)


async def _refuse_on_card(callback: CallbackQuery, services: Services, relay_id: int, text: str) -> None:
    """A refused «в подписках» / «в базовых» action: the reason as an alert, the fresh card."""
    await safe_callback_answer(callback, text, show_alert=True)
    await _show_card(callback, services, relay_id)


async def _subs_preconditions(callback: CallbackQuery, services: Services, relay: Relay, action: str) -> bool:
    """What refuses the action before anything is planned or written. True: go on."""
    assert callback.from_user is not None
    if action == SUBS_ADD and not relay.enabled:
        # An alert is plain text: the label goes in unescaped.
        await _refuse_on_card(callback, services, relay.id, t("err_relay_subs_add_disabled", relay=relay.label))
        return False
    if action == SUBS_REMOVE:
        try:
            await services.relays.check_basic_keeps_a_server(callback.from_user.id, relay.id, in_subscriptions=False)
        except InvalidOperation as exc:
            await _refuse_on_card(callback, services, relay.id, service_error_text(exc))
            return False
    if _subscriptions_on(services) and bundle_runner.running:
        await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
        return False
    return True


async def _show_subs_plan(callback: CallbackQuery, services: Services, relay: Relay, action: str) -> None:
    """Dry-run the action over every active subscription and show the plan."""
    assert callback.from_user is not None
    if not await _subs_preconditions(callback, services, relay, action):
        return
    if not _subscriptions_on(services):
        # No issued subscription to touch: the action is the flag alone.
        await safe_callback_answer(callback)
        await _edit(
            callback,
            t(f"relay_subs_plan_flag_only_{action}", label=h(relay.label)),
            relay_subs_confirm_keyboard(relay.id, action),
        )
        return
    await safe_callback_answer(callback, t("aio_planning"))
    try:
        summary = await services.key_bundles.reconcile_relay_members(
            relay.name, _SUBS_ACTIONS[action], actor_user_id=callback.from_user.id, dry_run=True
        )
    except Exception as exc:
        logger.warning("Relay subscription plan failed: relay=%s action=%s", relay.name, action, exc_info=True)
        await _edit(
            callback,
            t("aio_failed", title=_subs_title(relay, action), error=h(service_error_text(exc))),
            relay_subs_report_keyboard(relay.id, action, retry=False),
        )
        return
    await _edit(callback, relay_subs_plan_text(relay, action, summary), relay_subs_confirm_keyboard(relay.id, action))


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":subs:(add|rm)$"))
async def relay_subs_plan(callback: CallbackQuery, services: Services) -> None:
    """«Добавить в подписки» / «Убрать из подписок»: the plan, nothing written."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        try:
            relay = await services.relays.get(callback.from_user.id, _relay_id(callback.data))
        except NotFound:
            await _relay_gone(callback, services)
            return
        await _show_subs_plan(callback, services, relay, callback.data.split(":")[4])
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":toggle:subs(:ok)?$"))
async def relay_subs_legacy_toggle(callback: CallbackQuery, services: Services) -> None:
    """The former «в подписках» toggle still in the chat history: the plan of what it
    means now (add or remove, by the relay's current state) — nothing is written."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        try:
            relay = await services.relays.get(callback.from_user.id, _relay_id(callback.data))
        except NotFound:
            await _relay_gone(callback, services)
            return
        await _show_subs_plan(callback, services, relay, SUBS_REMOVE if relay.in_subscriptions else SUBS_ADD)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":subs:(add|rm):run$"))
async def relay_subs_run(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Confirmed: switch the flag, then add / remove the relay's members in every
    active subscription in the background (progress, then the report)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        action = callback.data.split(":")[4]
        actor = callback.from_user.id
        try:
            relay = await services.relays.get(actor, relay_id)
            if not await _subs_preconditions(callback, services, relay, action):
                return
            if not await require_totp(callback, state, services, action="relay_edit"):
                return
            try:
                result = await services.relays.update(actor, relay_id, in_subscriptions=action == SUBS_ADD)
            except InvalidOperation as exc:
                await _refuse_on_card(callback, services, relay_id, service_error_text(exc))
                return
        except NotFound:
            await _relay_gone(callback, services)
            return
        flag_notice = t(f"relay_subs_flag_{action}", label=h(result.relay.label))
        if not _subscriptions_on(services):
            await safe_callback_answer(callback, t("relay_saved_short"))
            await _show_card(callback, services, relay_id, flag_notice)
            return
        # The check and the start have no await between them, so a double tap
        # cannot start two runs.
        if bundle_runner.running:
            await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
            await _show_card(callback, services, relay_id, f"{flag_notice}\n\n{t('relay_subs_run_later')}")
            return
        bundle_runner.start(
            run_relay_members(
                services, _message(callback), actor, result.relay, action, should_stop=bundle_runner.stop_requested
            )
        )
        await safe_callback_answer(callback, t("aio_started"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def run_relay_members(
    services: Services,
    message: Message | InaccessibleMessage,
    actor_user_id: int,
    relay: Relay,
    action: str,
    *,
    timer: Timer | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """The background run: progress while it goes, the report when it is done.

    Never raises — a background task's exception would only surface as an
    «exception was never retrieved» log line; the admin gets the error instead.
    """
    title = _subs_title(relay, action)
    progress = ProgressReporter(message, title, timer=timer)
    try:
        await progress.start()
        summary = await progress.view.run(services.key_bundles.reconcile_relay_members(
            relay.name,
            _SUBS_ACTIONS[action],
            actor_user_id=actor_user_id,
            on_progress=progress,
            should_stop=should_stop,
        ))
        retry = bool(summary.with_outcome(ReconcileOutcome.FAILED, ReconcileOutcome.PARTIAL) or summary.remaining)
        await progress.finish(
            reconcile_report_text(title, summary), relay_subs_report_keyboard(relay.id, action, retry=retry)
        )
    except Exception as exc:
        logger.exception("Relay subscription run failed: relay=%s action=%s", relay.name, action)
        await progress.finish(
            t("aio_failed", title=title, error=h(service_error_text(exc))),
            relay_subs_report_keyboard(relay.id, action, retry=True), ok=False,
        )


# ── «👁 в базовых»: what BASIC subscriptions serve (render-time only) ──────────


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":basic$"))
async def relay_basic_toggle(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Show / hide this relay's children in BASIC subscriptions. Instant and
    reversible; refused when BASIC subscriptions would be left with no server."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
            if not await require_totp(callback, state, services, action="relay_edit"):
                return
            try:
                result = await services.relays.update(
                    callback.from_user.id, relay_id, basic_visible=not relay.basic_visible
                )
            except InvalidOperation as exc:
                await _refuse_on_card(callback, services, relay_id, service_error_text(exc))
                return
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback, t("relay_saved_short"))
        key = "relay_basic_saved_on" if result.relay.basic_visible else "relay_basic_saved_off"
        await _show_card(callback, services, relay_id, t(key, label=h(result.relay.label)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":basic:off$"))
async def relay_basic_hide(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🙈 Скрыть из базовых подписок» of a relay network alert (services/relay_net.py):
    hides only — pressed twice, or after someone else hid it, it changes nothing."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
            if relay.basic_visible:
                if not await require_totp(callback, state, services, action="relay_edit"):
                    return
                try:
                    relay = (await services.relays.update(callback.from_user.id, relay_id, basic_visible=False)).relay
                except InvalidOperation as exc:
                    await _refuse_on_card(callback, services, relay_id, service_error_text(exc))
                    return
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback, t("relay_saved_short"))
        await _show_card(callback, services, relay_id, t("relay_basic_saved_off", label=h(relay.label)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:relays:mainbasic")
async def relays_main_basic_toggle(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The main server's «👁 в базовых» (it has no card: the switch is on the list)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        actor = callback.from_user.id
        current = await services.relays.main_basic_visible(actor)
        if not await require_totp(callback, state, services, action="relay_edit"):
            return
        try:
            visible = await services.relays.set_main_basic_visible(actor, not current)
        except InvalidOperation as exc:
            await safe_callback_answer(callback, service_error_text(exc), show_alert=True)
            await _show_list(callback, services)
            return
        await safe_callback_answer(callback, t("relay_saved_short"))
        await _show_list(callback, services, t("relays_main_basic_saved_on" if visible else "relays_main_basic_saved_off"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":check$"))
async def relay_check_now(callback: CallbackQuery, services: Services) -> None:
    """«Проверить сейчас»: one health pass (traffic + the agent), its verdict on the page."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback, t("relay_check_running"))
        probe = await services.relay_health.probe_now(relay)
        reason = _reason(services)
        notice = t(
            "relay_check_result",
            icon=LEVEL_ICONS.get(probe.level, "⚪️"),
            host=code(probe.host),
            reason=reason(probe) if reason is not None else "",
        )
        await _show_card(callback, services, relay_id, notice)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":addsrc$"))
async def relay_add_host_to_sources(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """After a host change: add the relay's (IPv4) host to its source IPs."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
            if ipv4_address(relay.host) is None:
                await safe_callback_answer(callback, t("action_stale"), show_alert=True)
                await _show_card(callback, services, relay_id)
                return
            if not await require_totp(callback, state, services, action="relay_edit"):
                return
            result = await services.relays.add_source_ip(callback.from_user.id, relay_id, relay.host)
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback, t("relay_saved_short"))
        await _show_card(callback, services, relay_id, _update_notice(result))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── delete ────────────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":del$"))
async def relay_delete_prompt(callback: CallbackQuery, services: Services) -> None:
    """No keys: one confirmation. Keys: delete them too / disable instead / cancel.
    A relay with an agent says that ``uninstall`` runs on the relay first."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay, usage = await services.relays.usage(callback.from_user.id, relay_id)
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback)
        await _edit(callback, relay_delete_text(relay, usage), relay_delete_keyboard(relay, has_keys=usage.keys > 0))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":del:(yes|keys|disable|rec:[01])$"))
async def relay_delete_execute(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        parts = callback.data.split(":")
        action = parts[4]
        actor = callback.from_user.id
        try:
            relay = await services.relays.get(actor, relay_id)
        except NotFound:
            await _relay_gone(callback, services)
            return
        managed = relay.agent is not None and not agent_uninstalled(relay.agent)
        with_keys = action == "keys" or (action == "rec" and parts[5] == "1")
        relay_side = action != "rec"
        # Each call names its action literally: DANGEROUS_ACTIONS is the inventory.
        if action == "disable":
            allowed = await require_totp(callback, state, services, action="relay_edit")
        elif with_keys:
            allowed = await require_totp(callback, state, services, action="relay_delete_keys")
        elif managed and relay_side:
            allowed = await require_totp(callback, state, services, action="relay_uninstall")
        else:
            allowed = await require_totp(callback, state, services, action="relay_delete")
        if not allowed:
            return
        try:
            if action == "disable":
                await services.relays.update(actor, relay_id, enabled=False)
                await safe_callback_answer(callback, t("relay_saved_short"))
                await _show_card(callback, services, relay_id, t("relay_disabled_instead", label=h(relay.label)))
                return
            await safe_callback_answer(callback, t("relay_deleting"))
            try:
                report = await services.relays.delete(actor, relay_id, with_keys=with_keys, relay_side=relay_side)
            except ServiceError as exc:
                if not relay_side or not _agent_failure(exc):
                    raise
                await _edit(
                    callback,
                    t("relay_unreachable", error=h(service_error_text(exc))),
                    relay_unreachable_keyboard(relay_id, with_keys=with_keys),
                )
                return
        except NotFound:
            await _relay_gone(callback, services)
            return
        if report.deleted:
            await _show_list(callback, services, _deletion_notice(report))
            return
        if action == "yes" and report.failed_key_id is None and not report.deleted_key_ids and report.remaining_keys:
            # Keys appeared since the prompt (none were there then): show the
            # screen that offers to delete them too.
            current, usage = await services.relays.usage(actor, relay_id)
            notice = _deletion_notice(report)
            await _edit(
                callback,
                f"{notice}\n\n{relay_delete_text(current, usage)}",
                relay_delete_keyboard(current, has_keys=usage.keys > 0),
            )
            return
        await _show_card(callback, services, relay_id, _deletion_notice(report))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── field edits: host / source IPs / label (rename) / note ────────────────────


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":edit:(host|src|label|note)$"))
async def relay_edit_start(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        field = callback.data.rsplit(":", 1)[-1]
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
        except NotFound:
            await _relay_gone(callback, services, state)
            return
        if not await require_totp(callback, state, services, action="relay_edit"):
            return
        current = {
            "host": relay.host,
            "src": format_ipv4_networks(relay.source_ips),
            "label": relay.label,
            "note": relay.note or t("none"),
        }[field]
        await safe_callback_answer(callback)
        await state.set_state(_EDIT_STATES[field])
        await state.update_data(relay_id=relay_id)
        await _edit(
            callback,
            t(f"relay_edit_{field}_prompt", label=h(relay.label), value=code(current), name=code(relay.name)),
            relay_cancel_keyboard(f"admin:relay:{relay_id}"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _apply_edit(message: Message, state: FSMContext, services: Services, field: str) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        data = await state.get_data()
        raw_id = data.get("relay_id")
        if raw_id is None:
            await state.clear()
            await message.answer(t("action_stale_msg"))
            return
        relay_id = int(raw_id)
        actor = message.from_user.id
        if not await still_elevated(services, actor):
            await _reauth(message, state, relay_id)
            return
        value = message.text or ""
        try:
            if field == "host":
                result = await services.relays.update(actor, relay_id, host=value)
            elif field == "src":
                result = await services.relays.update(actor, relay_id, source_ips=value)
            elif field == "label":
                await services.relays.check_label(actor, value, exclude_relay_id=relay_id)
                result = await services.relays.update(actor, relay_id, label=value)
            else:
                result = await services.relays.update(actor, relay_id, note=value)
        except NotFound:
            await state.clear()
            text, markup = await _list_screen(services, actor, t("err_relay_not_found"))
            await message.answer(text, reply_markup=markup)
            return
        except InvalidOperation as exc:
            await _retry(message, exc, f"admin:relay:{relay_id}")
            return
        await state.clear()
        text, markup = await _card_screen(
            services, actor, relay_id, _update_notice(result), suggest_source_ip=result.suggest_source_ip
        )
        await message.answer(text, reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(AdminRelayStates.edit_host)
async def relay_edit_host(message: Message, state: FSMContext, services: Services) -> None:
    await _apply_edit(message, state, services, "host")


@router.message(AdminRelayStates.edit_source_ips)
async def relay_edit_source_ips(message: Message, state: FSMContext, services: Services) -> None:
    await _apply_edit(message, state, services, "src")


@router.message(AdminRelayStates.edit_label)
async def relay_edit_label(message: Message, state: FSMContext, services: Services) -> None:
    await _apply_edit(message, state, services, "label")


@router.message(AdminRelayStates.edit_note)
async def relay_edit_note(message: Message, state: FSMContext, services: Services) -> None:
    await _apply_edit(message, state, services, "note")


# ── «Добавить relay»: name → public host → the main server's name → the code ──


@router.callback_query(F.data == "admin:relay:add")
async def relay_add_start(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        if not services.relays.agents_available:
            await safe_callback_answer(callback, t("relay_agent_unavailable"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="relay_pair"):
            return
        suggestion = await services.relays.suggest_name(callback.from_user.id)
        await state.set_state(AdminRelayStates.add_name)
        await state.update_data(relay_draft={"suggestion": suggestion or ""})
        await safe_callback_answer(callback)
        await _edit(callback, t("relay_add_name_prompt"), add_name_keyboard(suggestion))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _draft(state: FSMContext) -> dict[str, str]:
    data = await state.get_data()
    draft = data.get("relay_draft")
    return {str(k): str(v) for k, v in draft.items()} if isinstance(draft, dict) else {}


async def _after_name(message: Message, state: FSMContext, services: Services, actor: int, raw: str, *, edit: bool) -> None:
    try:
        name = await services.relays.check_new_name(actor, raw)
    except InvalidOperation as exc:
        await _retry(message, exc, "admin:relays")
        return
    draft = await _draft(state)
    draft["name"] = name
    await state.update_data(relay_draft=draft)
    await state.set_state(AdminRelayStates.add_host)
    text, markup = t("relay_add_host_prompt", name=h(name)), relay_cancel_keyboard("admin:relays")
    if edit:
        await safe_edit_message_text(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


@router.callback_query(AdminRelayStates.add_name, F.data == "admin:relay:add:nm")
async def relay_add_suggested_name(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        draft = await _draft(state)
        await safe_callback_answer(callback)
        await _after_name(_message(callback), state, services, callback.from_user.id, draft.get("suggestion", ""), edit=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminRelayStates.add_name)
async def relay_add_name(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        await _after_name(message, state, services, message.from_user.id, message.text or "", edit=False)
    except Exception as exc:
        await answer_message_error(message, exc)


async def _ask_target(message: Message, state: FSMContext, services: Services, *, edit: bool) -> None:
    await state.set_state(AdminRelayStates.add_target)
    draft = await _draft(state)
    target = services.relays.default_target()
    key = "relay_add_target_prompt" if target else "relay_add_target_prompt_none"
    text = t(key, name=h(draft.get("name", "")), host=code(draft.get("host", "")))
    markup = target_keyboard(target, "admin:relay:add:tg", "admin:relays")
    if edit:
        await safe_edit_message_text(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


@router.message(AdminRelayStates.add_host)
@router.message(AdminRelayStates.add_host_ipv4)
async def relay_add_host(message: Message, state: FSMContext, services: Services) -> None:
    """The PUBLIC host for links. A DNS name goes on; an IPv4 address is allowed but
    warned about first (a burned IP has to be changed at every client)."""
    try:
        if not await _guard_message(message, services):
            return
        try:
            host = parse_relay_host(message.text or "")
        except InvalidOperation as exc:
            await _retry(message, exc, "admin:relays")
            return
        draft = await _draft(state)
        draft["host"] = host
        await state.update_data(relay_draft=draft)
        if host_is_ipv4(host):
            await state.set_state(AdminRelayStates.add_host_ipv4)
            await message.answer(t("relay_add_host_ipv4", host=code(host)), reply_markup=add_ipv4_keyboard(host))
            return
        await _ask_target(message, state, services, edit=False)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(AdminRelayStates.add_host_ipv4, F.data == "admin:relay:add:ipok")
async def relay_add_keep_ipv4(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        await _ask_target(_message(callback), state, services, edit=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _show_pairing(message: Message, issued: IssuedPairing, relay: Relay | None, *, edit: bool) -> None:
    text, markup = pairing_text(issued, relay), pairing_keyboard(issued.pairing)
    if edit:
        await safe_edit_message_text(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _issue_new(message: Message, state: FSMContext, services: Services, actor: int, target: str, *, edit: bool) -> None:
    if not await still_elevated(services, actor):
        await _reauth(message, state)
        return
    draft = await _draft(state)
    try:
        issued = await services.relays.issue_new(
            actor, name=draft.get("name", ""), host=draft.get("host", ""), target_host=target
        )
    except InvalidOperation as exc:
        await _retry(message, exc, "admin:relays")
        return
    await state.clear()
    await _show_pairing(message, issued, None, edit=edit)


@router.callback_query(AdminRelayStates.add_target, F.data == "admin:relay:add:tg")
async def relay_add_default_target(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await safe_callback_answer(callback)
        target = services.relays.default_target() or ""
        await _issue_new(_message(callback), state, services, callback.from_user.id, target, edit=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminRelayStates.add_target)
async def relay_add_target(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        await _issue_new(message, state, services, message.from_user.id, (message.text or "").strip(), edit=False)
    except Exception as exc:
        await answer_message_error(message, exc)


# ── the agent of a relay ──────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:attach$"))
async def relay_attach(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🔗 Подключить агент»: a code for THIS relay — no name asked, nothing about the
    relay or its keys changes."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
        except NotFound:
            await _relay_gone(callback, services, state)
            return
        if relay.agent is not None:
            await safe_callback_answer(callback, t("relay_agent_already", name=relay.name), show_alert=True)
            await _show_card(callback, services, relay_id)
            return
        if not services.relays.agents_available:
            await safe_callback_answer(callback, t("relay_agent_unavailable"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="relay_pair"):
            return
        target = services.relays.default_target()
        await safe_callback_answer(callback)
        if target is None:
            await state.set_state(AdminRelayStates.attach_target)
            await state.update_data(relay_id=relay_id)
            await _edit(
                callback,
                t("relay_attach_target_prompt", label=h(relay.label)),
                relay_cancel_keyboard(f"admin:relay:{relay_id}"),
            )
            return
        await state.clear()
        issued = await services.relays.issue_attach(callback.from_user.id, relay_id, target_host=target)
        await _show_pairing(_message(callback), issued, relay, edit=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminRelayStates.attach_target)
async def relay_attach_target(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        relay_id = int((await state.get_data()).get("relay_id") or 0)
        if not await still_elevated(services, message.from_user.id):
            await _reauth(message, state, relay_id)
            return
        try:
            issued = await services.relays.issue_attach(
                message.from_user.id, relay_id, target_host=(message.text or "").strip()
            )
        except InvalidOperation as exc:
            await _retry(message, exc, f"admin:relay:{relay_id}")
            return
        await state.clear()
        relay = await services.relays.get(message.from_user.id, relay_id)
        await _show_pairing(message, issued, relay, edit=False)
    except Exception as exc:
        await answer_message_error(message, exc)


# ── «⬆️ Обновить агент»: the plan, then the deploy with its progress (D) ───────

# How often the bot asks a running update where it is (`update-status`, a second ssh
# session — through the hub too): the animation runs locally in between.
UPDATE_POLL_SECONDS = 10.0
# The one step of an agent that cannot report steps (older than AGENT_UPDATE_STATUS).
LEGACY_STEP = "update"


def deploy_step_titles() -> list[tuple[str, str]]:
    return [(step, t(f"deploy_step_{step}")) for step in DEPLOY_STEPS]


def apply_deploy_progress(view: ProgressMessage, progress: object) -> bool:
    """The agent's ``progress`` (deploy_progress of the deploy's output so far) onto
    the message's steps; junk is ignored. True when it moved a step or the tests."""
    if not isinstance(progress, dict):
        return False
    moved = False
    steps = progress.get("steps")
    if isinstance(steps, dict):
        for key, state in steps.items():
            if key in DEPLOY_STEPS and state in STATES:
                view.set(str(key), str(state))
                moved = True
    tests = progress.get("tests")
    if isinstance(tests, dict):
        done, total = tests.get("done"), tests.get("total")
        view.set("tests", view.step("tests").state,
                 done=done if isinstance(done, int) and done >= 0 else None,
                 total=total if isinstance(total, int) and total > 0 else None)
        moved = True
    return moved


class UpdatePoller:
    """``update-status`` every :data:`UPDATE_POLL_SECONDS` next to the long ``update``
    call, onto *view* (waits through the view's timer, bot/progress.py).

    * An answer that arrives after :meth:`stop` is DROPPED: the update's own result
      decides the steps then. (A poll still in flight when the update ended used to
      land after the final ✅ and put «🔄 тесты» back on the result.)
    * An agent that does not know ``update-status`` (``fetch`` answers None) turns the
      view into its one line (:meth:`legacy_view`) and polling ends.
    * *mine* says whether an answer tells of the run this view shows: the progress of
      another one (a previous deploy that never wrote its end) is not drawn, and the first
      answer of this run pins it (:attr:`run_seen`, *on_run* — services/relays.py own_update).
    """

    def __init__(self, view: ProgressMessage, fetch: Callable[[], Awaitable[dict[str, Any] | None]],
                 legacy_line: str, *, mine: Callable[[dict[str, Any]], bool] | None = None,
                 on_run: Callable[[dict[str, Any]], Awaitable[None]] | None = None) -> None:
        self.view = view
        self.fetch = fetch
        self.legacy_line = legacy_line
        self.legacy = False
        self.seen = False  # a real progress of the deploy arrived (its steps are not a guess)
        self.last: dict[str, Any] | None = None  # the last update.json read
        self.mine = mine
        self.on_run = on_run
        self.run_seen: dict[str, Any] | None = None  # the pin of this run, once seen running
        self._stop = asyncio.Event()

    def stop(self) -> None:
        self._stop.set()

    async def pin(self, update: dict[str, Any]) -> None:
        """This run was seen running (its commit and release come a moment after its start).
        Pinned for good: a later run never takes its place."""
        from services.relays import update_run

        run = update_run(update)
        if "started_at" in run and self.own(update) and run != self.run_seen:
            self.run_seen = run
            if self.on_run is not None:
                await self.on_run(run)

    def legacy_view(self) -> None:
        self.legacy = True
        self.view.steps = steps_of([(LEGACY_STEP, self.legacy_line)], **{LEGACY_STEP: "run"})

    def own(self, update: dict[str, Any]) -> bool:
        """Not the answer of another run than the pinned one."""
        return self.run_seen is None or update.get("started_at") == self.run_seen.get("started_at")

    async def run(self) -> None:
        while not await self.view.timer.wait(self._stop, UPDATE_POLL_SECONDS):
            try:
                update = await self.fetch()
            except ServiceError:
                continue
            if self._stop.is_set():
                return
            if update is None:
                self.legacy_view()
                await self.view.push(force=True)
                return
            self.last = update
            if not self.own(update) or (self.mine is not None and "started_at" in update and not self.mine(update)):
                continue
            if update.get("state") == "running":
                await self.pin(update)
            if apply_deploy_progress(self.view, update.get("progress")):
                self.seen = True


async def _progress_edit(message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
    """bot/progress.py's edit through this module's ``safe_edit_message_text``."""
    return await safe_edit_message_text(message, text, reply_markup=reply_markup)  # type: ignore[arg-type]


class UpdateRuns:
    """The relay updates running in this process, numbered: a second «Обновить» while one
    runs answers «уже идёт, запуск #N» and starts nothing."""

    def __init__(self) -> None:
        self._seq = 0
        self._running: dict[int, int] = {}

    def running(self, relay_id: int) -> int | None:
        return self._running.get(relay_id)

    def start(self, relay_id: int) -> int | None:
        """A number for a new run of *relay_id*; None while one runs."""
        if relay_id in self._running:
            return None
        self._seq += 1
        self._running[relay_id] = self._seq
        return self._seq

    def finish(self, relay_id: int) -> None:
        self._running.pop(relay_id, None)


UPDATE_RUNS = UpdateRuns()


def _update_view(message: object, relay: Relay, *, rollback: bool = False) -> ProgressMessage:
    title = t("relay_rollback_title" if rollback else "relay_update_title", name=h(relay.name))
    return ProgressMessage(message, title, steps_of(deploy_step_titles()), edit=_progress_edit)  # type: ignore[arg-type]


def _legacy_line(relay: Relay) -> str:
    return t("relay_update_legacy", version=agent_release(relay.agent))


def _legacy_agent(relay: Relay) -> bool:
    """The agent is known (from its last status) to be older than ``update-status``."""
    return agent_older_than(relay.agent, AGENT_UPDATE_STATUS)


def _update_plan(relay: Relay, *, needs_code: bool = False, rollback: bool = False) -> str:
    """The plan of «Обновить агент» / «↩️ Откатить релиз»: every step ⚪ (an agent that cannot
    report steps: its one line), what happens, and the one confirmation (or the code that is it)."""
    view = _update_view(None, relay, rollback=rollback)
    if _legacy_agent(relay):
        view.steps = steps_of([(LEGACY_STEP, _legacy_line(relay))])
    view.footer = t("relay_rollback_plan_note" if rollback else "relay_update_plan_note") + "\n\n" + (
        t("relay_update_confirm_code") if needs_code else t("relay_update_confirm_hint")
    )
    return view.text(activity=False)


def _update_log_keyboard(relay_id: int) -> InlineKeyboardMarkup:
    """While the update runs: only «📄 Лог»."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [nav.button(t("btn_wizard_log"), f"admin:relay:{relay_id}:ag:log")],
    ])


async def _attach_if_running(callback: CallbackQuery, services: Services, relay_id: int) -> bool:
    """«⬆️ Обновить» / «↩️ Откатить» while a deploy already runs ON THE RELAY (started before
    a restart of the bot, or by another session): this message follows it — nothing new
    starts, so no confirmation is asked. False when none runs."""
    assert callback.from_user is not None
    running = await services.relays.running_deploy(callback.from_user.id, relay_id)
    if running is None:
        return False
    await safe_callback_answer(callback, t("relay_update_attaching"))
    if await _relay_update_run(_message(callback), callback.from_user.id, relay_id, services, attach=running) is None:
        await _answer_running(callback, relay_id)
    return True


async def _answer_running(callback: CallbackQuery, relay_id: int) -> bool:
    number = UPDATE_RUNS.running(relay_id)
    if number is None:
        return False
    await safe_callback_answer(callback, t("relay_update_already_running", id=number), show_alert=True)
    return True


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:up$"))
async def relay_agent_update(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«⬆️ Обновить агент»: THIS message becomes the plan — every step ⚪ and «✅
    Подтвердить» / «✖️ Отмена»; with TOTP the code prompt instead, the code being the
    confirmation (the gate in place). A press while an update runs: «уже идёт, запуск #N»."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        if await _answer_running(callback, relay_id):
            return
        if await _attach_if_running(callback, services, relay_id):
            return
        relay = await services.relays.get(callback.from_user.id, relay_id)
        if not await require_totp_in_place(
            callback, state, services, action="relay_update", screen=_update_plan(relay, needs_code=True),
            resume=f"admin:relay:{relay_id}:ag:up:ok", back=f"admin:relay:{relay_id}", edit=safe_edit_message_text,
        ):
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, _update_plan(relay), reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [nav.button(t("btn_relay_update_confirm"), f"admin:relay:{relay_id}:ag:up:ok")],
            [nav.button(t("btn_relay_update_cancel"), f"admin:relay:{relay_id}")],
        ]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _close_failed(view: ProgressMessage, poller: UpdatePoller, step: str) -> bool:
    """The steps of a failed update; False when nothing is known about them (no step
    from the result, no real progress) — then no list is shown and no step is ❌.

    The step comes from the result (deploy.sh's marker, else what its text tells —
    services/deploy_result.py); without it only a step the agent's progress REPORTED
    as running may be marked. Never a guess onto the first step."""
    if step in DEPLOY_STEPS:
        if poller.legacy:
            view.steps = steps_of(deploy_step_titles())
        view.fail_at(step)
        return True
    if poller.seen and any(s.state == "run" for s in view.steps):
        view.fail_running()
        return True
    return False


def _override_rows(relay: Relay, paths: tuple[str, ...]) -> list[list[InlineKeyboardButton]]:
    """«🧹 Убрать чужую настройку входа» for each foreign sshd override the result names."""
    if agent_older_than(relay.agent, AGENT_SSHD_OVERRIDE):
        return []
    # The button comes from the service; its callback carries this screen's origin.
    return [
        [nav.button(str(button.text), str(button.callback_data)) for button in remove_button(relay.id, path)]
        for path in paths[:4]
    ]


def _override_manual(relay: Relay, paths: tuple[str, ...]) -> str:
    """An agent too old to remove it: the one-time fix by hand (the update that would
    bring the new agent is the very deploy the override stops)."""
    if not paths or not agent_older_than(relay.agent, AGENT_SSHD_OVERRIDE):
        return ""
    moves = "\n".join(f"mv {path} /root/attic/" for path in paths)
    return t("relay_sshd_override_manual", version=h(agent_release(relay.agent)), commands=h(moves))


# The deploy a run watches, kept in schema_meta (services/tracked_ops.py) while it runs: a
# bot restart picks it up again (:func:`resume_relay_deploy`). target: the relay's id.
DEPLOY_OP_KIND = "relay_deploy"


class _DeployScreen:
    """Where a run is shown: the handler's message, or — after the bot's restart — the
    chat and message ids it stored (edited by id; a message that can no longer be edited
    is replaced by a new one, and the stored op follows it)."""

    def __init__(self, message: object | None = None, *, bot: Any = None, chat_id: int | None = None,
                 message_id: int | None = None) -> None:
        self.message = message
        self.bot = bot
        chat = getattr(message, "chat", None)
        self.chat_id = chat_id if chat_id is not None else getattr(chat, "id", None)
        self.message_id = message_id if message_id is not None else getattr(message, "message_id", None)
        # Called once a new message replaced the old one (the stored op follows it).
        self.on_move: Callable[[], Awaitable[None]] | None = None

    async def edit(self, _message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
        if self.bot is None:
            return await _progress_edit(self.message, text, reply_markup=reply_markup)
        from aiogram.exceptions import TelegramBadRequest

        from bot.messages import cap_telegram_html

        text = cap_telegram_html(text)
        if self.chat_id is None:
            return False
        if self.message_id is not None:
            try:
                await self.bot.edit_message_text(text, chat_id=self.chat_id, message_id=self.message_id,
                                                 reply_markup=reply_markup)
                return True
            except TelegramBadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return True
                logger.info("relay deploy: its message is not editable (%s) — sending a new one", exc)
        sent = await self.bot.send_message(self.chat_id, text, reply_markup=reply_markup)
        self.message_id = getattr(sent, "message_id", None)
        if self.on_move is not None:
            await self.on_move()
        return True


def _tracked(services: Services) -> Any:
    """services.tracked_ops (services/tracked_ops.py) — None in a world that has none."""
    return getattr(services, "tracked_ops", None)


async def _store_op(services: Services, relay_id: int, screen: _DeployScreen, *, actor: int, command: str,
                    started_at: int, previous: int | None = None) -> None:
    """Keep the run in schema_meta — and keep it pointing at *screen*'s message when a new
    message replaces it. *previous*: the started_at of the update.json that was on the
    relay before this run (never this run's verdict). The marks of THIS run already
    stored (``audited``) stay."""
    ops = _tracked(services)
    if ops is None:
        return
    from services.tracked_ops import TrackedOp

    async def store() -> None:
        current = await ops.get(DEPLOY_OP_KIND, str(relay_id))
        kept = dict(current.data) if current is not None and current.started_at == started_at else {}
        data: dict[str, Any] = {**kept, "command": command}
        if previous is not None:
            data["previous"] = previous
        await ops.put(TrackedOp(kind=DEPLOY_OP_KIND, target=str(relay_id), started_at=started_at, initiator=actor,
                                chat_id=screen.chat_id, message_id=screen.message_id, data=data))

    screen.on_move = store
    await store()


async def _mark_run(services: Services, relay_id: int, run: dict[str, Any]) -> None:
    """The pin of the followed run (services/relays.py own_update): a restart keeps it."""
    ops = _tracked(services)
    if ops is not None:
        await ops.annotate(DEPLOY_OP_KIND, str(relay_id), {"run": run})


async def _mark_audited(services: Services, relay_id: int) -> None:
    """The run's audit row is written: a resumed follower never writes another."""
    ops = _tracked(services)
    if ops is not None:
        await ops.annotate(DEPLOY_OP_KIND, str(relay_id), {"audited": True})


async def _drop_op(services: Services, relay_id: int) -> None:
    ops = _tracked(services)
    if ops is not None:
        await ops.drop(DEPLOY_OP_KIND, str(relay_id))


def _stopping(services: Services) -> bool:
    ops = _tracked(services)
    return bool(ops is not None and ops.stopping)


def _result_text(relay: Relay, view: ProgressMessage, notice: str, *, shown: bool, rollback: bool) -> str:
    title = t("relay_rollback_title" if rollback else "relay_update_title", name=h(relay.name))
    if not shown:
        return f"{title}\n\n{notice}"
    steps = view.text(activity=False).split("\n", 2)[-1].strip()
    return f"{title}\n{steps}\n\n{notice}"


def _success_notice(update: dict[str, Any], *, rollback: bool) -> str:
    notice = t("relay_agent_rolled_back" if rollback else "relay_agent_updated",
               message=h(say_sentence(service_text(update, "message"))))
    warnings = deploy_warnings_from(update.get("warnings"))
    if warnings:
        notice += "\n" + deploy_warnings_text(warnings)
    return notice


def _done_steps(view: ProgressMessage, poller: UpdatePoller, update: dict[str, Any]) -> bool:
    """The steps of a deploy that ended well; False — there was nothing to deploy, so there
    are no steps to show (what the list holds then is another deploy's, or nothing)."""
    if update.get("state") == "noop":
        return False
    if poller.legacy:
        view.steps = steps_of(deploy_step_titles())
    view.complete()
    return True


async def _failed_notice(services: Services, view: ProgressMessage, poller: UpdatePoller, relay: Relay,
                         exc: RelayUpdateFailed) -> tuple[str, bool, list[list[InlineKeyboardButton]]]:
    shown = _close_failed(view, poller, exc.failure.step)
    notice = t("relay_agent_update_failed_cause") + "\n" + deploy_failure_text(exc.failure)
    rows: list[list[InlineKeyboardButton]] = []
    paths = exc.failure.sshd_overrides
    if paths:
        monitor = getattr(services, "sshd_override", None)
        if monitor is not None:
            await monitor.remember(relay.id, paths)
        manual = _override_manual(relay, paths)
        notice += "\n\n" + (manual or t("relay_sshd_override_hint"))
        rows = _override_rows(relay, paths)
    return notice, shown, rows


async def _run_update(
    actor: int, services: Services, view: ProgressMessage, poller: UpdatePoller, relay: Relay, *,
    rollback: bool = False, started_at: int | None = None, previous: int | None = None,
) -> tuple[str, list[list[InlineKeyboardButton]]] | None:
    """The long ``update`` (``rollback``) with the animation; the result's text and its extra
    buttons (None: the relay is gone — the plain card/list). Its ssh session dying while
    the deploy may go on (:class:`RelayDeployDetached`): the run follows ``update-status``
    instead (:func:`_follow_deploy`) (relay_update_detached). *previous*:
    :func:`_store_op`'s."""
    shown = True
    rows: list[list[InlineKeyboardButton]] = []
    call = services.relays.rollback_agent if rollback else services.relays.update_agent
    try:
        try:
            reply = await view.run(call(actor, relay.id, started_at=started_at,
                                        on_audited=lambda: _mark_audited(services, relay.id),
                                        seen=lambda: poller.run_seen))
        finally:
            # Before any final state: a poll answer from now on is dropped.
            poller.stop()
        raw_update = reply.payload.get("update")
        update: dict[str, Any] = raw_update if isinstance(raw_update, dict) else {}
        shown = _done_steps(view, poller, update)
        notice = _success_notice(update, rollback=rollback)
    except NotFound:
        return None
    except RelayDeployDetached as exc:
        # The poller already read THIS run's update.json running: the start is confirmed.
        from services.relays import judge_update
        from services.tracked_ops import RUNNING

        confirmed = poller.last is not None and judge_update(
            poller.last, command="rollback" if rollback else "update", started_at=exc.started_at,
            previous=previous) == RUNNING
        return await _follow_deploy(actor, services, view, poller, relay, rollback=rollback,
                                    started_at=exc.started_at, confirmed=confirmed or poller.run_seen is not None,
                                    cause=exc.cause, previous=previous)
    except RelayUpdateFailed as exc:
        notice, shown, rows = await _failed_notice(services, view, poller, relay, exc)
    except ServiceError as exc:
        if _stopping(services):
            raise asyncio.CancelledError from exc  # the bot's own stop cut it: no ❌
        shown = _close_failed(view, poller, "")
        notice = t("relay_agent_update_failed", error=h(service_error_text(exc)))
    return _result_text(relay, view, notice, shown=shown, rollback=rollback), rows


async def _follow_deploy(
    actor: int, services: Services, view: ProgressMessage, poller: UpdatePoller, relay: Relay, *,
    rollback: bool, started_at: int, confirmed: bool, cause: ServiceError | None, wait_first: bool = True,
    footer: str | None = None, previous: int | None = None, audited: bool = False,
    run: dict[str, Any] | None = None,
) -> tuple[str, list[list[InlineKeyboardButton]]] | None:
    """The deploy goes on without the session that started it: ``update-status`` every
    :data:`UPDATE_POLL_SECONDS` until it is over (services/tracked_ops.py :func:`follow`),
    its progress on the same steps; then its verdict as if the session had lived. Never
    started (only a previous run's update.json): *cause*, the ssh error. The bot stopping
    meanwhile: nothing is shown (CancelledError) — the next start picks it up again.
    *footer*: the line under the steps while it is followed (attached, resumed); by
    default «связь потеряна» (relay_update_detached). *previous*: :func:`_store_op`'s;
    *audited*: this run's audit row was written before a restart (none is written again).
    *run*: its pin, when it was seen running already — the verdict is that run's own, also when
    a later one has replaced update.json (services/relays.py own_update)."""
    from services.relays import (
        UPDATE_FOLLOW_LIMIT_SECONDS,
        UPDATE_START_GRACE_SECONDS,
        UPDATE_UNREACHABLE_LIMIT_SECONDS,
        judge_update,
        own_update,
        unit_gone_update,
    )
    from services.tracked_ops import FINISHED, OUTCOME_FINISHED, OUTCOME_UNCONFIRMED, RUNNING, follow, steady

    command = "rollback" if rollback else "update"
    ops = _tracked(services)
    if ops is not None and ops.stopping:
        raise asyncio.CancelledError  # the bot's own stop cut the session: nothing is drawn
    legacy_marker = "__legacy__"
    view.footer = footer or t("relay_update_detached" if confirmed else "relay_update_detached_checking")
    await view.push(force=True)

    if run is not None:
        poller.run_seen = run

    async def fetch() -> dict[str, Any] | None:
        answer = await services.relays.update_status(actor, relay.id)
        if answer is None:
            return {legacy_marker: True}
        update, unit = answer
        if not update:
            return None
        own = own_update(update, poller.run_seen, started_at=started_at, previous=previous)
        # A later run replaced this one's verdict and does not say yet how it ended.
        return {**update, "_unknown": True} if own is None else {**own, "_unit": unit}

    def judge(status: Any) -> str:
        if status.get(legacy_marker):
            return FINISHED
        if status.get("_unknown"):
            return RUNNING
        return judge_update(status, command=command, started_at=started_at, unit=status.get("_unit"),
                            previous=previous)

    async def on_status(status: Any) -> None:
        view.footer = footer or t("relay_update_detached")
        if status.get("_unknown"):
            return
        await poller.pin(status)
        if apply_deploy_progress(view, status.get("progress")):
            poller.seen = True

    stop = ops.stop_event if ops is not None else None
    result = await view.run(follow(
        fetch, steady(judge, lambda status: status.get("state") == "running", now=view.timer.now),
        timer=view.timer, interval=UPDATE_POLL_SECONDS, limit=UPDATE_FOLLOW_LIMIT_SECONDS,
        start_grace=UPDATE_START_GRACE_SECONDS, unreachable_limit=UPDATE_UNREACHABLE_LIMIT_SECONDS,
        confirmed=confirmed, on_status=on_status, stop=stop, first_at_once=not wait_first,
    ))
    view.footer = ""
    shown = True
    rows: list[list[InlineKeyboardButton]] = []
    cause_text = h(service_error_text(cause)) if cause is not None else t("relay_ssh_dropped")
    once: dict[str, Any] = {"audit": not audited, "on_audited": lambda: _mark_audited(services, relay.id)}
    try:
        status = dict(result.status or {})
        status.pop("_unit", None)
        if status.get(legacy_marker):
            # An agent that cannot report the deploy: its ssh error, as before.
            await services.relays.abandon_followed(actor, relay.id, command, outcome="unconfirmed",
                                                   cause=(cause.key if cause is not None else None) or "relay_ssh_dropped",
                                                   **once)
            shown = _close_failed(view, poller, "")
            notice = t("relay_agent_update_failed", error=cause_text)
        elif result.outcome == OUTCOME_FINISHED:
            if status.get("state") == "running":  # its unit is gone without a verdict
                status = unit_gone_update(status)
            reply = await services.relays.finish_followed(actor, relay.id, command, status, **once)
            update = reply.payload.get("update")
            final = update if isinstance(update, dict) else {}
            shown = _done_steps(view, poller, final)
            notice = _success_notice(final, rollback=rollback) + "\n" + t("relay_update_followed")
        elif result.outcome == OUTCOME_UNCONFIRMED:
            await services.relays.abandon_followed(actor, relay.id, command, outcome="unconfirmed",
                                                   cause=(cause.key if cause is not None else None) or "relay_ssh_dropped",
                                                   **once)
            shown = _close_failed(view, poller, "")
            notice = t("relay_update_unconfirmed", error=cause_text)
        else:
            await services.relays.abandon_followed(actor, relay.id, command, outcome="timeout", cause="", **once)
            notice = t("relay_update_follow_timeout", minutes=int(UPDATE_FOLLOW_LIMIT_SECONDS // 60))
    except NotFound:
        return None
    except RelayUpdateFailed as exc:
        notice, shown, rows = await _failed_notice(services, view, poller, relay, exc)
        notice += "\n" + t("relay_update_followed")
    return _result_text(relay, view, notice, shown=shown, rollback=rollback), rows


async def _relay_update_run(
    message: Message | None, actor: int, relay_id: int, services: Services, *, rollback: bool = False,
    screen: _DeployScreen | None = None, resumed: Any = None, attach: dict[str, Any] | None = None,
) -> int | None:
    """The update itself on *message*: the long agent call and, next to it,
    ``update-status`` every :data:`UPDATE_POLL_SECONDS` (:class:`UpdatePoller`); only
    «📄 Лог» under it while it runs; the result with «⬅️ Назад» at the end. The run's
    number — None when one already runs.

    An agent older than ``update-status`` (its version from the last status, or its
    «not an agent command» to the first poll) shows ONE line with the activity, never a
    list of steps that cannot move.

    A deploy already running on the relay (*attach*, or found by
    :meth:`RelayService.running_deploy` before starting): this run follows it instead of
    starting another. *resumed* (a services.tracked_ops.TrackedOp): the bot restarted
    while it ran — the stored chat and message show it again. The run is kept in
    schema_meta until its result is on the screen; the bot's stop leaves it there."""
    number = UPDATE_RUNS.start(relay_id)
    if number is None:
        return None
    screen = screen or _DeployScreen(message)
    try:
        relay = await services.relays.get(actor, relay_id)
        previous: int | None = None  # the update.json before this run: never its verdict
        audited = False
        pinned: dict[str, Any] | None = None
        if resumed is None and attach is None and not _legacy_agent(relay):
            attach, previous = await services.relays.deploy_probe(actor, relay_id)
        if resumed is not None:
            stamp = resumed.data.get("previous")
            previous = stamp if isinstance(stamp, int) and not isinstance(stamp, bool) else None
            audited = resumed.data.get("audited") is True
            kept = resumed.data.get("run")
            pinned = dict(kept) if isinstance(kept, dict) and isinstance(kept.get("started_at"), int) else None
        from services.relays import judge_update, update_kind, update_run
        from services.tracked_ops import RUNNING

        if attach is not None:
            rollback = update_kind(attach) == "rollback"
            pinned = update_run(attach)
        view = _update_view(None, relay, rollback=rollback)
        view.edit = screen.edit
        view.markup = _update_log_keyboard(relay_id)
        command = "rollback" if rollback else "update"
        started = int(time.time())
        poller = UpdatePoller(
            view, lambda: services.relays.update_progress(actor, relay_id), _legacy_line(relay),
            mine=lambda update: judge_update(update, command=command, started_at=started, previous=previous) == RUNNING,
            on_run=lambda run: _mark_run(services, relay_id, run),
        )
        result: tuple[str, list[list[InlineKeyboardButton]]] | None
        if resumed is not None or attach is not None:
            started = int(resumed.started_at) if resumed is not None else int((attach or {})["started_at"])
            view.start("preflight")
            if attach is not None:
                apply_deploy_progress(view, attach.get("progress"))
                poller.seen = True
            await _store_op(services, relay_id, screen, actor=actor, command=command, started_at=started,
                            previous=previous)
            footer = (t("relay_update_resumed") if resumed is not None
                      else t("relay_update_attached", time=h(when(started, TIME))))
            result = await _follow_deploy(actor, services, view, poller, relay, rollback=rollback,
                                          started_at=started, confirmed=attach is not None, cause=None,
                                          wait_first=attach is not None, footer=footer, previous=previous,
                                          audited=audited, run=pinned)
            await _show_result(screen, services, relay_id, result)
        else:
            await _store_op(services, relay_id, screen, actor=actor, command=command, started_at=started,
                            previous=previous)
            if _legacy_agent(relay):
                poller.legacy_view()
            else:
                view.start("preflight")
            await view.push(force=True)
            polling = asyncio.create_task(poller.run()) if not poller.legacy else None
            try:
                result = await _run_update(actor, services, view, poller, relay, rollback=rollback,
                                           started_at=started, previous=previous)
                await _show_result(screen, services, relay_id, result)
            finally:
                if polling is not None:
                    # Not cancelled: an ssh call in flight finishes on its own (its answer is
                    # dropped) — after the result is on the screen, which never waits for it.
                    await asyncio.gather(polling, return_exceptions=True)
    finally:
        UPDATE_RUNS.finish(relay_id)
    return number


async def _show_result(screen: _DeployScreen, services: Services, relay_id: int,
                       result: tuple[str, list[list[InlineKeyboardButton]]] | None) -> None:
    """The run's result with «📄 Лог» and «⬅️ Назад»; then the run is no longer watched —
    unless the result could not be shown (Telegram refused the edit, rate limits included):
    the run stays stored, and the next start of the bot shows its verdict (audited once)."""
    back = [nav.button(t("btn_back"), f"admin:relay:{relay_id}")]
    if result is None:
        shown = await screen.edit(None, t("err_relay_not_found"), reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[nav.button(t("btn_back"), "admin:relays")]]))
    else:
        body, rows = result
        log = [nav.button(t("btn_wizard_log"), f"admin:relay:{relay_id}:ag:log")]
        shown = await screen.edit(None, body, reply_markup=InlineKeyboardMarkup(inline_keyboard=[*rows, log, back]))
    if not shown and result is not None:
        logger.warning("relay %s: the deploy's result could not be shown — kept for the next start", relay_id)
        return
    await _drop_op(services, relay_id)


async def resume_relay_deploy(bot: Any, services: Services, op: Any) -> None:
    """After the bot's restart: follow the relay deploy *op* (a TrackedOp of
    :data:`DEPLOY_OP_KIND`) again, in its stored message (or a new one)."""
    try:
        relay_id = int(op.target)
    except ValueError:
        await _drop_op(services, 0)
        return
    rollback = op.data.get("command") == "rollback"
    screen = _DeployScreen(bot=bot, chat_id=op.chat_id if op.chat_id is not None else op.initiator,
                           message_id=op.message_id)
    try:
        number = await _relay_update_run(None, op.initiator, relay_id, services, rollback=rollback, screen=screen,
                                         resumed=op)
    except NotFound:
        await _drop_op(services, relay_id)
        return
    except ServiceError as exc:
        logger.warning("relay %s: the deploy cannot be followed after the restart (%s)", relay_id, exc.key)
        await _drop_op(services, relay_id)
        return
    if number is None:
        logger.info("relay %s: its deploy is already followed in this process", relay_id)


def install_relay_deploy_resumer(bot: Any, services: Services) -> None:
    """Register :func:`resume_relay_deploy` with services.tracked_ops (bot/app.py, main.py)."""
    ops = _tracked(services)
    if ops is None:
        return

    async def resume(op: Any) -> None:
        await resume_relay_deploy(bot, services, op)

    ops.register(DEPLOY_OP_KIND, resume)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:up:ok$"))
async def relay_agent_update_run(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Подтвердить»: the update, in this message (:func:`_relay_update_run`)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        if await _answer_running(callback, relay_id):
            return
        relay = await services.relays.get(callback.from_user.id, relay_id)
        if not await require_totp_in_place(
            callback, state, services, action="relay_update", screen=_update_plan(relay, needs_code=True),
            resume=f"admin:relay:{relay_id}:ag:up:ok", back=f"admin:relay:{relay_id}", edit=safe_edit_message_text,
        ):
            return
        await safe_callback_answer(callback, t("relay_agent_updating"))
        if await _relay_update_run(_message(callback), callback.from_user.id, relay_id, services) is None:
            await _answer_running(callback, relay_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@register_resume(r"admin:relay:\d+:ag:up:ok")
async def relay_agent_update_resume(resume: Resume) -> None:
    """A correct TOTP code on the plan: it was the confirmation — the update starts here."""
    relay_id = _relay_id(resume.data)
    try:
        await require_superadmin(resume.services, resume.user.id)
        number = await _relay_update_run(resume.message, resume.user.id, relay_id, resume.services)
        if number is None:
            await safe_edit_message_text(
                resume.message, t("relay_update_already_running", id=UPDATE_RUNS.running(relay_id) or "?"),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [nav.button(t("btn_back"), f"admin:relay:{relay_id}")]]),
            )
    except ServiceError as exc:
        await safe_edit_message_text(resume.message, h(service_error_text(exc)), reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[nav.button(t("btn_back"), f"admin:relay:{relay_id}")]]))


# ── «↩️ Откатить релиз»: back to the previous release, the update's own flow ─────

@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:rb$"))
async def relay_agent_rollback(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«↩️ Откатить релиз»: THIS message becomes the plan, as «⬆️ Обновить агент»'s — every
    step ⚪ and the one confirmation (with TOTP, the code). The agent picks the previous
    release itself (the newest one behind the relay's checkout)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        if await _answer_running(callback, relay_id):
            return
        if await _attach_if_running(callback, services, relay_id):
            return
        relay = await services.relays.get(callback.from_user.id, relay_id)
        if agent_older_than(relay.agent, AGENT_ROLLBACK):
            await safe_callback_answer(callback, t("relay_rollback_agent_old", version=agent_release(relay.agent)),
                                       show_alert=True)
            return
        if not await require_totp_in_place(
            callback, state, services, action="relay_rollback", screen=_update_plan(relay, needs_code=True, rollback=True),
            resume=f"admin:relay:{relay_id}:ag:rb:ok", back=f"admin:relay:{relay_id}", edit=safe_edit_message_text,
        ):
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, _update_plan(relay, rollback=True), reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [nav.button(t("btn_relay_update_confirm"), f"admin:relay:{relay_id}:ag:rb:ok")],
                [nav.button(t("btn_relay_update_cancel"), f"admin:relay:{relay_id}")],
            ]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:rb:ok$"))
async def relay_agent_rollback_run(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Подтвердить»: the rollback, in this message (the update's progress and result)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        if await _answer_running(callback, relay_id):
            return
        relay = await services.relays.get(callback.from_user.id, relay_id)
        if not await require_totp_in_place(
            callback, state, services, action="relay_rollback", screen=_update_plan(relay, needs_code=True, rollback=True),
            resume=f"admin:relay:{relay_id}:ag:rb:ok", back=f"admin:relay:{relay_id}", edit=safe_edit_message_text,
        ):
            return
        await safe_callback_answer(callback, t("relay_agent_rolling_back"))
        if await _relay_update_run(_message(callback), callback.from_user.id, relay_id, services, rollback=True) is None:
            await _answer_running(callback, relay_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@register_resume(r"admin:relay:\d+:ag:rb:ok")
async def relay_agent_rollback_resume(resume: Resume) -> None:
    """A correct TOTP code on the plan: it was the confirmation — the rollback starts here."""
    relay_id = _relay_id(resume.data)
    try:
        await require_superadmin(resume.services, resume.user.id)
        number = await _relay_update_run(resume.message, resume.user.id, relay_id, resume.services, rollback=True)
        if number is None:
            await safe_edit_message_text(
                resume.message, t("relay_update_already_running", id=UPDATE_RUNS.running(relay_id) or "?"),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [nav.button(t("btn_back"), f"admin:relay:{relay_id}")]]),
            )
    except ServiceError as exc:
        await safe_edit_message_text(resume.message, h(service_error_text(exc)), reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[nav.button(t("btn_back"), f"admin:relay:{relay_id}")]]))


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:log$"))
async def relay_agent_update_log(callback: CallbackQuery, services: Services) -> None:
    """«📄 Лог»: the end of the update's deploy log on the relay, as a file (read-only;
    it runs next to the update itself)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        relay = await services.relays.get(callback.from_user.id, relay_id)
        got = await services.relays.update_log(callback.from_user.id, relay_id)
        if got is None:
            await safe_callback_answer(
                callback, t("relay_update_log_old_agent", version=agent_release(relay.agent)), show_alert=True)
            return
        path, text = got
        await safe_callback_answer(callback)
        name = f"relay-{relay.name}-{path.rsplit('/', 1)[-1] or 'deploy.log'}"
        await _message(callback).answer_document(
            BufferedInputFile(redact_text(text).encode("utf-8"), filename=name[:120]),
            caption=t("relay_update_log_caption", name=h(relay.name), path=code(path)),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:hub$"))
async def relay_via_hub_toggle(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🛟 Через hub»: the bot reaches this relay's agent through the hub, always
    (the hub's jump line is rewritten to open it)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
            if not await require_totp(callback, state, services, action="relay_edit"):
                return
            try:
                result = await services.relays.set_via_hub(callback.from_user.id, relay_id, not relay.via_hub)
            except InvalidOperation as exc:
                await _refuse_on_card(callback, services, relay_id, service_error_text(exc))
                return
        except NotFound:
            await _relay_gone(callback, services)
            return
        await safe_callback_answer(callback, t("relay_saved_short"))
        key = "relay_via_hub_saved_on" if result.relay.via_hub else "relay_via_hub_saved_off"
        notice = t(key, label=h(result.relay.label))
        if result.sync_error is not None:
            notice = f"{notice}\n{t('relay_via_hub_sync_failed', error=h(service_error_text(result.sync_error)))}"
        await _show_card(callback, services, relay_id, notice)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:inconf$"))
async def relay_input_confirm(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🛡 Подтвердить входной фильтр»: input-confirm from a NEW ssh session of the bot."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        if not await require_totp(callback, state, services, action="relay_edit"):
            return
        await safe_callback_answer(callback, t("relay_input_confirming"))
        try:
            reply = await services.relays.confirm_input(callback.from_user.id, relay_id)
            status = str(reply.payload.get("input_status") or "—")
            notice = t("relay_input_confirmed", status=h(say(status)))
        except NotFound:
            await _relay_gone(callback, services)
            return
        except ServiceError as exc:
            notice = t("relay_input_confirm_failed", error=h(service_error_text(exc)))
        await _show_card(callback, services, relay_id, notice)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:fw$"))
async def relay_agent_forward(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
        except NotFound:
            await _relay_gone(callback, services, state)
            return
        agent = relay.agent
        if agent is None or agent_uninstalled(agent):
            await safe_callback_answer(callback, t("relay_agent_not_managed"), show_alert=True)
            await _show_card(callback, services, relay_id)
            return
        if not await require_totp(callback, state, services, action="relay_apply"):
            return
        await state.set_state(AdminRelayStates.forward)
        await state.update_data(relay_id=relay_id)
        await safe_callback_answer(callback)
        await _message(callback).answer(
            t(
                "relay_agent_ask_forward",
                current=code(f"{agent.target_host} tcp={format_ports(agent.tcp_ports)} udp={format_ports(agent.udp_ports)}"),
            ),
            reply_markup=relay_cancel_keyboard(f"admin:relay:{relay_id}"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


def parse_forward_input(text: str) -> tuple[str, str, str]:
    """``<target> tcp=443[,…] udp=443[,…]`` — the words in any order after the target."""
    words = (text or "").split()
    if not words or len(words) > 3:
        raise InvalidOperation("формат: <имя> tcp=443 udp=443", key="relay_agent_forward_format")
    target, tcp, udp = words[0], "", ""
    for word in words[1:]:
        key, _, value = word.partition("=")
        if key == "tcp" and not tcp:
            tcp = value
        elif key == "udp" and not udp:
            udp = value
        else:
            raise InvalidOperation("формат: <имя> tcp=443 udp=443", key="relay_agent_forward_format")
    return target, tcp, udp


@router.message(AdminRelayStates.forward)
async def relay_agent_forward_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        relay_id = int((await state.get_data()).get("relay_id") or 0)
        if not await still_elevated(services, message.from_user.id):
            await _reauth(message, state, relay_id)
            return
        relay = await services.relays.get(message.from_user.id, relay_id)
        agent = relay.agent
        if agent is None:
            await state.clear()
            await message.answer(t("relay_agent_not_managed"), reply_markup=relay_back_keyboard(relay_id))
            return
        try:
            target, tcp, udp = parse_forward_input(message.text or "")
        except InvalidOperation as exc:
            await _retry(message, exc, f"admin:relay:{relay_id}")
            return
        progress = await message.answer(t("relay_agent_applying"))
        try:
            await services.relays.change_forward(
                message.from_user.id, relay_id, target_host=target,
                tcp=tcp or format_ports(agent.tcp_ports), udp=udp or format_ports(agent.udp_ports),
            )
            notice = t("relay_agent_forward_done")
        except ServiceError as exc:
            notice = t("relay_agent_forward_failed", error=h(service_error_text(exc)))
        await state.clear()
        text, markup = await _card_screen(services, message.from_user.id, relay_id, notice)
        await safe_edit_message_text(progress, text, reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


# ── «🔑 Добавить мой SSH-ключ» (docs/relay.md «Adding your SSH key») ────────────


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:key$"))
async def relay_ssh_key(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The card's (and the «no personal key» alert's) button: ask for ONE public key line."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
        except NotFound:
            await _relay_gone(callback, services, state)
            return
        agent = relay.agent
        if agent is None or agent_uninstalled(agent):
            await safe_callback_answer(callback, t("relay_agent_not_managed"), show_alert=True)
            await _show_card(callback, services, relay_id)
            return
        if agent_older_than(agent, AGENT_AUTHORIZED_KEY):
            await safe_callback_answer(callback, t("relay_ssh_key_agent_old", name=relay.name,
                                                   version=agent_release(agent)), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="relay_ssh_key"):
            return
        await state.set_state(AdminRelayStates.ssh_key)
        await state.update_data(relay_id=relay_id)
        await safe_callback_answer(callback)
        await _message(callback).answer(
            t("relay_ssh_key_ask", name=code(relay.name)),
            reply_markup=relay_cancel_keyboard(f"admin:relay:{relay_id}"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminRelayStates.ssh_key)
async def relay_ssh_key_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        relay_id = int((await state.get_data()).get("relay_id") or 0)
        if not await still_elevated(services, message.from_user.id):
            await _reauth(message, state, relay_id)
            return
        try:
            key = parse_operator_key(message.text or "")
        except InvalidOperation as exc:
            if refusal_reason(exc) == "private":
                # A private key in the chat: take it off the screen at least (best effort).
                with contextlib.suppress(Exception):
                    await message.delete()
            await _retry(message, exc, f"admin:relay:{relay_id}")
            return
        relay = await services.relays.get(message.from_user.id, relay_id)
        progress = await message.answer(t("relay_ssh_key_working", name=h(relay.name)))
        try:
            outcome = await services.relays.add_authorized_key(message.from_user.id, relay_id, key)
        except ServiceError as exc:
            await state.clear()
            await safe_edit_message_text(progress, t("relay_ssh_key_failed", error=h(service_error_text(exc))),
                                         reply_markup=relay_back_keyboard(relay_id))
            return
        await state.clear()
        others = any(r.id != relay_id for r in await services.relays.managed(message.from_user.id))
        await safe_edit_message_text(progress, _ssh_key_result_text(outcome.relay.name, outcome.added,
                                                                    outcome.fingerprint, key.label, key.bits,
                                                                    outcome.personal_keys),
                                     reply_markup=relay_ssh_key_done_keyboard(relay_id, key.tag, others=others))
    except Exception as exc:
        await answer_message_error(message, exc)


def _ssh_key_result_text(name: str, added: bool, fingerprint: str, label: str, bits: int, personal: int | None) -> str:
    lines = [t("relay_ssh_key_added" if added else "relay_ssh_key_present", name=h(name), fingerprint=code(fingerprint),
               label=h(label), bits=bits)]
    if personal is not None:
        lines.append(t("relay_agent_status_personal_keys", count=personal))
    lines.append(t("relay_ssh_key_kept"))
    return "\n".join(lines)


def _ssh_key_push_line(push: AuthorizedKeyPush) -> str:
    name = h(f"{push.relay.label} · {push.relay.name}")
    if push.outcome is not None:
        return t("relay_ssh_key_all_added" if push.outcome.added else "relay_ssh_key_all_present", name=name)
    error = service_error_text(push.error) if push.error is not None else t("internal_error")
    return t("relay_ssh_key_all_failed", name=name, error=h(error))


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:keyall:[0-9a-f]{10}$"))
async def relay_ssh_key_all(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«📤 Применить ко всем relay»: the key just added, onto every other managed relay."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        actor = callback.from_user.id
        relay_id = _relay_id(callback.data)
        if not await require_totp(callback, state, services, action="relay_ssh_key"):
            return
        key = await services.relays.operator_key(actor, callback.data.rsplit(":", 1)[1])
        if key is None:
            await safe_callback_answer(callback, t("relay_ssh_key_stale"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await _edit(callback, t("relay_ssh_key_all_working", fingerprint=code(key.fingerprint)),
                    InlineKeyboardMarkup(inline_keyboard=[]))
        try:
            pushes = await services.relays.add_authorized_key_everywhere(actor, key, skip_relay_id=relay_id)
        except Exception as exc:
            await show_callback_error(callback, exc, relay_back_keyboard(relay_id))
            return
        lines = [t("relay_ssh_key_all_title", fingerprint=code(key.fingerprint))]
        lines.extend(_ssh_key_push_line(push) for push in pushes)
        if not pushes:
            lines.append(t("relay_ssh_key_all_none"))
        await _edit(callback, "\n".join(lines), relay_back_keyboard(relay_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🔁 Перезагрузка по расписанию» (docs/relay.md «Scheduled reboot») ─────────


async def _reboot_relay(callback: CallbackQuery, services: Services, state: FSMContext | None) -> Relay | None:
    """The relay of a reboot button, managed by an agent — or None (told why)."""
    assert callback.from_user is not None and callback.data is not None
    relay_id = _relay_id(callback.data)
    try:
        relay = await services.relays.get(callback.from_user.id, relay_id)
    except NotFound:
        await _relay_gone(callback, services, state)
        return None
    if relay.agent is None or agent_uninstalled(relay.agent):
        await safe_callback_answer(callback, t("relay_agent_not_managed"), show_alert=True)
        await _show_card(callback, services, relay_id)
        return None
    return relay


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:rbt$"))
async def relay_reboot(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The relay's slot of the scheduled reboot, and the bot's proposal (read-only)."""
    try:
        if not await _guard(callback, services):
            return
        # «Отмена» of «✏️ Задать сдвиг» comes back here: the typed step is over.
        await _leave_relay_wizard(state)
        relay = await _reboot_relay(callback, services, state)
        if relay is None:
            return
        assert callback.from_user is not None and relay.agent is not None
        auto = (await services.relays.reboot_slots(callback.from_user.id)).get(relay.id, REBOOT_OFFSET_DEFAULT)
        await safe_callback_answer(callback)
        await _edit(callback, reboot_screen_text(relay, auto),
                    relay_reboot_keyboard(relay.id, can_set=not agent_older_than(relay.agent, AGENT_REBOOT_OFFSET)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:rbt:set$"))
async def relay_reboot_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✏️ Задать сдвиг»: ask for the minutes after 01:00 UTC."""
    try:
        if not await _guard(callback, services):
            return
        relay = await _reboot_relay(callback, services, state)
        if relay is None:
            return
        assert callback.from_user is not None and relay.agent is not None
        if agent_older_than(relay.agent, AGENT_REBOOT_OFFSET):
            await safe_callback_answer(callback, t("relay_reboot_agent_old", name=relay.name,
                                                   version=agent_release(relay.agent)), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="relay_reboot"):
            return
        auto = (await services.relays.reboot_slots(callback.from_user.id)).get(relay.id, REBOOT_OFFSET_DEFAULT)
        await state.set_state(AdminRelayStates.reboot_offset)
        await state.update_data(relay_id=relay.id)
        await safe_callback_answer(callback)
        await _message(callback).answer(
            t("relay_reboot_ask", name=code(relay.name), auto=auto, main=reboot_clock(0),
              ex30=reboot_clock(30, utc=False), ex90=reboot_clock(90, utc=False),
              current=reboot_current_text(reboot_status_of(relay.agent.last_status))),
            reply_markup=relay_cancel_keyboard(f"admin:relay:{relay.id}:ag:rbt"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminRelayStates.reboot_offset)
async def relay_reboot_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        relay_id = int((await state.get_data()).get("relay_id") or 0)
        if not await still_elevated(services, message.from_user.id):
            await _reauth(message, state, relay_id)
            return
        try:
            minutes = parse_offset(message.text or "")
        except InvalidOperation as exc:
            await _retry(message, exc, f"admin:relay:{relay_id}:ag:rbt")
            return
        relay = await services.relays.get(message.from_user.id, relay_id)
        progress = await message.answer(t("relay_reboot_working", name=h(relay.name)))
        try:
            outcome = await services.relays.set_reboot_offset(message.from_user.id, relay_id, minutes)
        except ServiceError as exc:
            await state.clear()
            await safe_edit_message_text(progress, t("relay_reboot_failed", error=h(service_error_text(exc))),
                                         reply_markup=relay_back_keyboard(relay_id))
            return
        await state.clear()
        lines = [t("relay_reboot_done", name=h(outcome.relay.name), time=reboot_clock(minutes), minutes=minutes,
                   days=reboot_days(minutes))]
        if not outcome.applied:
            lines.append(t("relay_reboot_done_pending"))
        elif outcome.reboot is not None and outcome.reboot.next_run is not None:
            lines.append(t("relay_reboot_done_next", next=h(format_next(outcome.reboot.next_run) or "")))
        lines += await _window_conflict(services)
        await safe_edit_message_text(progress, "\n".join(lines), reply_markup=relay_back_keyboard(relay_id))
    except Exception as exc:
        await answer_message_error(message, exc)


async def _window_conflict(services: Services) -> list[str]:
    """The new slots against the maintenance window (services/schedule.py): said right here, with
    where to change it — a warning, the reboot is set."""
    packages = getattr(services, "packages", None)
    if packages is None:
        return []
    line = conflict_line(await packages.settings(), await packages.reboots())
    return ["", line + " " + t("sched_conflict_where")] if line else []


def _reboot_push_line(push: RebootPush) -> str:
    name = h(f"{push.relay.label} · {push.relay.name}")
    if push.unchanged:
        return t("relay_reboot_auto_unchanged", name=name, time=reboot_clock(push.minutes))
    if push.outcome is not None:
        key = "relay_reboot_auto_set" if push.outcome.applied else "relay_reboot_auto_set_pending"
        return t(key, name=name, time=reboot_clock(push.minutes), minutes=push.minutes)
    error = service_error_text(push.error) if push.error is not None else t("internal_error")
    return t("relay_reboot_auto_failed", name=name, error=h(error))


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:rbt:auto$"))
async def relay_reboot_auto(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«⚙️ Авто для всех relay»: every managed relay to the bot's slot, the hub last."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        if not await require_totp(callback, state, services, action="relay_reboot"):
            return
        await safe_callback_answer(callback)
        await _edit(callback, t("relay_reboot_auto_working"), InlineKeyboardMarkup(inline_keyboard=[]))
        try:
            pushes = await services.relays.auto_reboot_offsets(callback.from_user.id)
        except Exception as exc:
            await show_callback_error(callback, exc, relay_back_keyboard(relay_id))
            return
        lines = [t("relay_reboot_auto_title", main=reboot_clock(0))]
        lines.extend(_reboot_push_line(push) for push in pushes)
        if not pushes:
            lines.append(t("relay_reboot_auto_none"))
        lines += await _window_conflict(services)
        await _edit(callback, "\n".join(lines), relay_back_keyboard(relay_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:detach$"))
async def relay_detach_prompt(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        try:
            relay = await services.relays.get(callback.from_user.id, relay_id)
        except NotFound:
            await _relay_gone(callback, services)
            return
        if relay.agent is None:
            await safe_callback_answer(callback, t("relay_agent_not_managed"), show_alert=True)
            await _show_card(callback, services, relay_id)
            return
        await safe_callback_answer(callback)
        await _edit(callback, t("relay_detach_confirm", label=h(relay.label), name=code(relay.name)), relay_detach_keyboard(relay))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_RELAY_ACTION + r":ag:detach:(keep|uninst)$"))
async def relay_detach_execute(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        relay_id = _relay_id(callback.data)
        uninstall = callback.data.endswith(":uninst")
        if uninstall:
            allowed = await require_totp(callback, state, services, action="relay_uninstall")
        else:
            allowed = await require_totp(callback, state, services, action="relay_detach")
        if not allowed:
            return
        await safe_callback_answer(callback, t("relay_detaching"))
        try:
            report = await services.relays.detach_agent(callback.from_user.id, relay_id, uninstall=uninstall)
        except NotFound:
            await _show_card(callback, services, relay_id)
            return
        except ServiceError as exc:
            if not uninstall or not _agent_failure(exc):
                raise
            await _show_card(callback, services, relay_id, t("relay_detach_uninstall_failed", error=h(service_error_text(exc))))
            return
        key = "relay_detached_uninstalled" if report.uninstalled else "relay_detached"
        await _show_card(callback, services, relay_id, t(key, label=h(report.relay.label)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── pairing codes: view, cancel, connect ──────────────────────────────────────


async def _pairing_relay(services: Services, actor: int, pairing: RelayPairing) -> Relay | None:
    if pairing.kind != "attach" or pairing.relay_id is None:
        return None
    try:
        return await services.relays.get(actor, pairing.relay_id)
    except NotFound:
        return None


async def _open_pairing(callback: CallbackQuery, services: Services, pairing_id: int) -> None:
    assert callback.from_user is not None
    try:
        issued = await services.relays.show(callback.from_user.id, pairing_id)
    except NotFound:
        await safe_callback_answer(callback, t("relay_pair_not_pending"), show_alert=True)
        await _show_list(callback, services)
        return
    await safe_callback_answer(callback)
    relay = await _pairing_relay(services, callback.from_user.id, issued.pairing)
    await _show_pairing(_message(callback), issued, relay, edit=True)


@router.callback_query(F.data.regexp(r"^admin:rpair:\d+$"))
async def relay_pairing_view(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await _open_pairing(callback, services, _pairing_id(callback.data))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _cancel_pairing(callback: CallbackQuery, state: FSMContext, services: Services, pairing_id: int) -> None:
    assert callback.from_user is not None
    await _leave_relay_wizard(state)
    pairing = await services.relays.relays.get_pairing(pairing_id)
    await services.relays.cancel(callback.from_user.id, pairing_id)
    await safe_callback_answer(callback, t("relay_pairing_cancelled"))
    if pairing is not None and pairing.kind == "attach" and pairing.relay_id is not None:
        await _show_card(callback, services, pairing.relay_id)
        return
    await _show_list(callback, services)


@router.callback_query(F.data.regexp(r"^admin:rpair:\d+:x$"))
async def relay_pairing_cancel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await _cancel_pairing(callback, state, services, _pairing_id(callback.data))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _start_connect(callback: CallbackQuery, state: FSMContext, services: Services, pairing_id: int) -> None:
    assert callback.from_user is not None
    try:
        await services.relays.show(callback.from_user.id, pairing_id)  # still pending?
    except NotFound:
        await safe_callback_answer(callback, t("relay_pair_not_pending"), show_alert=True)
        await _show_list(callback, services)
        return
    if not await require_totp(callback, state, services, action="relay_connect"):
        return
    await state.set_state(AdminRelayStates.pair_address)
    await state.update_data(relay_pairing=pairing_id)
    await safe_callback_answer(callback)
    await _message(callback).answer(t("relay_ask_address"), reply_markup=relay_cancel_keyboard("admin:relays"))


@router.callback_query(F.data.regexp(r"^admin:rpair:\d+:go$"))
async def relay_connect(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await _start_connect(callback, state, services, _pairing_id(callback.data))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminRelayStates.pair_address)
async def relay_connect_address(message: Message, state: FSMContext, services: Services) -> None:
    """The relay's SSH address: the relay's host key is learned — NOT pinned — and its
    fingerprint shown, to compare with the installer's line on the relay."""
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        pairing_id = int((await state.get_data()).get("relay_pairing") or 0)
        if not await still_elevated(services, message.from_user.id):
            await _reauth(message, state)
            return
        progress = await message.answer(t("relay_host_key_probing"))
        try:
            probe = await services.relays.probe_host_key(message.from_user.id, pairing_id, message.text or "")
        except ServiceError as exc:
            await safe_edit_message_text(
                progress,
                t("relay_connect_failed", error=h(service_error_text(exc))),
                reply_markup=pairing_retry_keyboard(pairing_id),
            )
            return
        await state.clear()
        await safe_edit_message_text(
            progress,
            t("relay_host_key_check", ssh=code(f"{probe.ssh_host}:{probe.ssh_port}"), fingerprint=code(probe.fingerprint)),
            reply_markup=host_key_keyboard(pairing_id, probe.tag),
        )
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(r"^admin:rpair:\d+:hk:[0-9a-f]{16}$"))
async def relay_host_key_confirm(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Совпадает»: the pairing completes PINNED to the key whose fingerprint was shown
    (TOTP: it is the pairing's own action, relay_connect — asked again if the code is no
    longer fresh; the learned key waits in the service meanwhile)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        parts = callback.data.split(":")
        pairing_id, tag = int(parts[2]), parts[4]
        probe = services.relays.host_key_probe(pairing_id)
        if probe is None or probe.tag != tag:
            await safe_callback_answer(callback, t("relay_host_key_stale"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="relay_connect"):
            return
        await safe_callback_answer(callback)
        await _edit(callback, t("relay_connecting"), InlineKeyboardMarkup(inline_keyboard=[]))
        try:
            outcome = await services.relays.complete(callback.from_user.id, pairing_id, confirmed=tag)
        except PairingCheckFailed as exc:
            await _edit(
                callback, t("relay_check_failed_pairing", checks=h(exc.checks.said())), pairing_retry_keyboard(pairing_id)
            )
            return
        except ServiceError as exc:
            await _edit(
                callback, t("relay_connect_failed", error=h(service_error_text(exc))), pairing_retry_keyboard(pairing_id)
            )
            return
        except Exception as exc:
            await show_callback_error(callback, exc, pairing_retry_keyboard(pairing_id))
            return
        await _edit(callback, outcome_text(outcome), relay_back_keyboard(outcome.relay.id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rpair:\d+:hk:no$"))
async def relay_host_key_reject(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«❌ Нет»: not the relay's key. The pairing is cancelled, the key is not kept."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        pairing_id = int(callback.data.split(":")[2])
        await _leave_relay_wizard(state)
        probe = await services.relays.reject_host_key(callback.from_user.id, pairing_id)
        await safe_callback_answer(callback, t("relay_pairing_cancelled"))
        fingerprint = code(probe.fingerprint) if probe is not None else "—"
        await _edit(
            callback, t("relay_host_key_rejected", fingerprint=fingerprint),
            InlineKeyboardMarkup(inline_keyboard=[[nav.button(t("btn_relays_back"), "admin:relays")]]),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── buttons of the two former sections still in the chat history ──────────────
#
# «Мастер настройки → Relay» (``wrl:*``) and the old manual «Добавить relay» steps
# of the panel lead to this screen: the relay's page, the code, or the list.


@router.callback_query(F.data.regexp(r"^wrl:"))
async def legacy_wizard_relay(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    # These buttons were the wizard's: the screen they open leads back to the wizard.
    with nav.origin_scope(nav.WIZARD):
        await _legacy_wizard_relay(callback, state, services)


async def _legacy_wizard_relay(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        parts = callback.data.split(":")
        kind = parts[1] if len(parts) > 1 else ""
        number = parts[2] if len(parts) > 2 and parts[2].isdigit() and 0 < int(parts[2]) < 10**9 else None
        await _leave_relay_wizard(state)
        if number is not None and kind in {"r", "st", "up", "fw", "del", "dk", "dr"}:
            await safe_callback_answer(callback)
            await _show_card(callback, services, int(number))
            return
        if number is not None and kind == "px":
            await _cancel_pairing(callback, state, services, int(number))
            return
        if number is not None and kind == "pc":
            await _start_connect(callback, state, services, int(number))
            return
        if number is not None and kind == "p":
            await _open_pairing(callback, services, int(number))
            return
        await safe_callback_answer(callback)
        await _show_list(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:(relay|rpair):"))
async def stale_relay_callback(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Anything else under the relay screen — the old manual add steps
    (``admin:relay:add:srcashost|labeldefault|confirm``) or a step button pressed
    outside its step: a short note and the list."""
    try:
        if not await _guard(callback, services):
            return
        await _leave_relay_wizard(state)
        await safe_callback_answer(callback, t("action_stale"), show_alert=True)
        await _show_list(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)
