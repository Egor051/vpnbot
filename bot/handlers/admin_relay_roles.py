"""Admin panel → «🛰 Relay» → «🧭 Роли и failover» (docs/relay-roles.md).

Where each relay stands (in Russia / abroad), the internal relays' own choice of an
upstream, SOCKS5 and the subscription's second URL through them, the checks from Russia.
A topology without internal relays shows its mode and the roles — everything else works
there as before, in «🛟 Режим фолбэка».

SUPERADMIN only: every handler checks it and the service checks it again. Every change is
behind the TOTP gate (``relay_failover``). Nothing is typed: every value is a button.
"""

from __future__ import annotations

import logging
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.keyboards.admin_relay_roles import (
    back_keyboard,
    change_roles_keyboard,
    checks_keyboard,
    confirm_keyboard,
    numbers_keyboard,
    order_keyboard,
    proxy_keyboard,
    roles_keyboard,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import ProgressMessage, steps_of
from bot.relay_roles import names_result_text, outcomes_text, plan_text, role_icon, screen_text, settings_line
from bot.totp_gate import require_totp
from i18n import t
from models.dto import RELAY_EXTERNAL, RELAY_INTERNAL
from services.errors import InvalidOperation, ServiceError
from services.relay_failover import RelayFailoverService
from services.relay_failover_monitor import report_text
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)

_LOCATIONS = {"i": RELAY_INTERNAL, "e": RELAY_EXTERNAL}


def _service(services: Services) -> RelayFailoverService:
    failover = getattr(services, "relay_failover", None)
    if failover is None:
        raise ServiceError("роли relay не подключены", key="rf_err_unavailable")
    return cast(RelayFailoverService, failover)


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


def _actor(callback: CallbackQuery) -> int:
    assert callback.from_user is not None
    return callback.from_user.id


async def _edit(callback: CallbackQuery, text: str, markup: InlineKeyboardMarkup) -> None:
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _show(callback: CallbackQuery, services: Services, notice: str | None = None) -> None:
    overview = await _service(services).overview(_actor(callback))
    checks = getattr(services, "ru_checks", None)
    await _edit(callback, screen_text(overview, checks.last if checks is not None else None, notice), roles_keyboard(overview))


async def _progress_edit(message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
    return await safe_edit_message_text(message, text, reply_markup=reply_markup)  # type: ignore[arg-type]


async def _relays_progress(callback: CallbackQuery, services: Services, title: str) -> ProgressMessage:
    """One step per relay, in the order the service takes them: external ones first."""
    overview = await _service(services).overview(_actor(callback))
    return ProgressMessage(
        callback.message, title,
        steps_of([(r.name, f"{role_icon(r)} {r.name}") for r in (*overview.external, *overview.internal)]), edit=_progress_edit,
    )


# ── the screen and the roles ──────────────────────────────────────────────────


@router.callback_query(F.data == "admin:rf")
async def roles_panel(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        await _show(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:rf:roles")
async def roles_change(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        overview = await _service(services).overview(_actor(callback))
        relays = sorted((*overview.internal, *overview.external, *(r for r, _ in overview.unknown)), key=lambda r: r.id)
        await _edit(callback, t("rf_roles_text"), change_roles_keyboard(relays))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:loc:\d{1,9}:[ie]$"))
async def role_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🏠 в РФ» / «🌍 за рубежом»: with the failover on, the relay is brought to its new role."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        *_, relay_id, letter = callback.data.split(":")
        relay = await _service(services).set_location(_actor(callback), int(relay_id), _LOCATIONS[letter])
        await safe_callback_answer(callback)
        await _show(callback, services, t("rf_role_saved", name=code(relay.name), role=t(f"rf_role_{relay.location}")))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the failover itself ───────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:rf:on")
async def failover_plan(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        service = _service(services)
        plan = await service.plan(_actor(callback))
        markup = back_keyboard() if plan.problem else confirm_keyboard(t("btn_rf_on_ok"), "admin:rf:on:ok")
        await _edit(callback, plan_text(plan, service.config), markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:rf:off")
async def failover_off_confirm(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        await _edit(callback, t("rf_off_confirm"), confirm_keyboard(t("btn_rf_off_ok"), "admin:rf:off:ok"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:(on|off):ok$"))
async def failover_switch(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """On / off, relay by relay. A bot restarted half-way finishes by itself: the wish is
    written first, and every relay that differs from it is brought there."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        await safe_callback_answer(callback)
        assert callback.data is not None
        on = callback.data == "admin:rf:on:ok"
        service = _service(services)
        view = await _relays_progress(callback, services, t("rf_progress_on") if on else t("rf_progress_off"))
        keys = {step.key for step in view.steps}

        async def on_progress(relay: str, step_state: str) -> None:
            if relay in keys:
                view.set(relay, step_state)
                await view.push(force=True)

        await view.push(force=True)
        run = service.enable if on else service.disable
        outcomes = await view.run(run(_actor(callback), on_progress=on_progress))
        await _show(callback, services, outcomes_text(outcomes))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:ret:\d{1,9}$"))
async def return_confirm(callback: CallbackQuery, services: Services) -> None:
    """«↩️ Вернуть на основной»: which relay, from which upstream."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        relay_id = int(callback.data.rsplit(":", 1)[1])
        relay = next((r for r in (await _service(services).overview(_actor(callback))).internal if r.id == relay_id), None)
        if relay is None:
            raise InvalidOperation("relay не найден", key="err_relay_not_found")
        await safe_callback_answer(callback)
        await _edit(callback, t("rf_return_confirm", name=code(relay.name)),
                    confirm_keyboard(t("btn_rf_return"), f"admin:rf:ret:{relay_id}:ok"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:ret:\d{1,9}:ok$"))
async def return_main(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        await safe_callback_answer(callback, t("rf_working"))
        try:
            relay = await _service(services).return_main(_actor(callback), int(callback.data.split(":")[3]))
        except ServiceError as exc:
            # Main is still dead for the relay: it refused and stays where it is.
            await _show(callback, services, f"❌ {h(service_error_text(exc))}")
            return
        await _show(callback, services, t("rf_returned", name=code(relay.name)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the thresholds and the order ──────────────────────────────────────────────


@router.callback_query(F.data == "admin:rf:num")
async def numbers(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        config = (await _service(services).overview(_actor(callback))).settings
        await _edit(callback, "\n".join([t("rf_numbers_text"), "", settings_line(config)]), numbers_keyboard(config))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:num:(fails|window|interval|back):\d{1,6}$"))
async def number_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        *_, key, value = callback.data.split(":")
        config = await _service(services).set_number(_actor(callback), key, int(value))
        await safe_callback_answer(callback, t("rf_saved"))
        await _edit(callback, "\n".join([t("rf_numbers_text"), "", settings_line(config)]), numbers_keyboard(config))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:rf:ord")
async def order(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        overview = await _service(services).overview(_actor(callback))
        await _edit(callback, t("rf_order_text"), order_keyboard(overview.external))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:up:\d{1,9}$"))
async def order_up(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        service = _service(services)
        await service.move_up(_actor(callback), int(callback.data.rsplit(":", 1)[1]))
        await safe_callback_answer(callback, t("rf_saved"))
        overview = await service.overview(_actor(callback))
        await _edit(callback, t("rf_order_text"), order_keyboard(overview.external))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── SOCKS5 and the subscription's second URL ──────────────────────────────────


async def _proxy_screen(callback: CallbackQuery, services: Services, notice: str | None = None) -> None:
    service = _service(services)
    on = service.config.proxy
    lines = [notice, ""] if notice else []
    if on:
        name = (await service.overview(_actor(callback))).proxy_name
        lines.append(t("rf_proxy_text_on", name=code(name or "—")))
    else:
        lines.append(t("rf_proxy_text_off", name=code(await service.proxy_candidate(_actor(callback)))))
    moved = bool(await service.fallback.proxy_notice())
    if moved:
        lines += ["", t("rf_proxy_notice_hint")]
    await _edit(callback, "\n".join(lines), proxy_keyboard(on=on, notice=moved))


@router.callback_query(F.data == "admin:rf:px")
async def proxy_panel(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        try:
            await _proxy_screen(callback, services)
        except ServiceError as exc:
            # No domain, no DNS token, every name taken: the reason instead of a dead button.
            await _show(callback, services, f"❌ {h(service_error_text(exc))}")
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:px:(on|off)$"))
async def proxy_switch(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The proxies' links through an internal relay, or back on main."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        await safe_callback_answer(callback, t("rf_working"))
        service = _service(services)
        if callback.data == "admin:rf:px:off":
            await service.proxy_off(_actor(callback))
            await _proxy_screen(callback, services, t("rf_proxy_off_done"))
            return
        view = ProgressMessage(callback.message, t("rf_progress_proxy"),
                               steps_of([(key, t(f"rf_step_{key}")) for key in ("ports", "dns", "links")]), edit=_progress_edit)

        async def on_progress(step: str, step_state: str) -> None:
            view.set(step, step_state)
            await view.push(force=True)

        await view.push(force=True)
        try:
            name = await view.run(service.proxy_on(_actor(callback), on_progress=on_progress))
        except ServiceError as exc:
            view.fail_running()
            await view.finish(t("rf_proxy_failed", error=h(service_error_text(exc))), back_keyboard())
            return
        await _proxy_screen(callback, services, t("rf_proxy_on_done", name=code(name)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:bk(:ok)?$"))
async def backup_toggle(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Off at once; on (``:ok``) only after the screen that says what a relay can do with it."""
    try:
        if not await _guard(callback, services):
            return
        on = callback.data == "admin:rf:bk:ok"
        if not on and not _service(services).config.backup:
            await safe_callback_answer(callback)
            await _edit(callback, t("rf_backup_confirm") + "\n\n" + t("rf_backup_risk"),
                        confirm_keyboard(t("btn_rf_backup_turn_on"), "admin:rf:bk:ok"))
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        await safe_callback_answer(callback, t("rf_working"))
        service = _service(services)
        outcomes = await service.set_backup(_actor(callback), on)
        failed = [o for o in outcomes if not o.ok]
        if on and service.backup_host is None:
            notice = t("rf_backup_on_waits")  # the screen below says what for
        else:
            notice = t("rf_backup_on_done", host=code(service.backup_host or "—")) if on else t("rf_backup_off_done")
        await _show(callback, services, "\n".join([notice, *([outcomes_text(outcomes)] if failed else [])]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the checks and the names of a dead relay ──────────────────────────────────


@router.callback_query(F.data == "admin:rf:chk")
async def check_now(callback: CallbackQuery, services: Services) -> None:
    """«🔍 Проверить сейчас»: both URLs and every way to the keys, from an internal relay."""
    try:
        if not await _guard(callback, services):
            return
        checks = getattr(services, "ru_checks", None)
        if checks is None:
            raise ServiceError("роли relay не подключены", key="rf_err_unavailable")
        await safe_callback_answer(callback, t("rf_working"))
        report = await checks.run()
        await _edit(callback, report_text(report) if report is not None else t("rf_ru_nobody"),
                    checks_keyboard(cert=report is not None and report.cert_refused))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:rf:home:\d{1,9}$"))
async def names_home(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«↩️ Вернуть имена»: what the bot moved off a dead relay points at it again."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        await safe_callback_answer(callback, t("rf_working"))
        moved, failed = await _service(services).return_names(_actor(callback), int(callback.data.rsplit(":", 1)[1]))
        await _show(callback, services, names_result_text(moved, failed))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("admin:rf"))
async def stale_roles_callback(callback: CallbackQuery, services: Services) -> None:
    """An old or damaged button of this section leads to its screen."""
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        await _show(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)
