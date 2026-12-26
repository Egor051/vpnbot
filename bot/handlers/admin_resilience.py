"""Admin panel → «🛰 Relay» → «🛡 Отказоустойчивость» (docs/failover.md).

One screen for both halves: the DNS names the bot moves to a spare server and the relays in
Russia that choose their way themselves. One switch, what is used now, what happens when a
server is gone, the order of the spares, the check from Russia, the drill; behind «⚙️
Дополнительно» — the thresholds, where the relays stand, SOCKS5 and the subscription through a
relay, and the DNS names' own settings (bot/handlers/admin_fallback.py).

SUPERADMIN only: every handler checks it and the service checks it again. Every change is
behind the TOTP gate (``relay_failover``). Nothing is typed here: every value is a button. The
buttons of the two screens it replaced (``admin:fb…``, ``admin:rf…``) lead here and change
nothing.
"""

from __future__ import annotations

import logging
import time
from typing import Any, cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup

from bot.container import Services
from bot.fsm.states import AdminFallbackStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text, show_callback_error
from bot.keyboards.admin_resilience import (
    MORE,
    back_keyboard,
    checks_keyboard,
    confirm_keyboard,
    drill_keyboard,
    main_keyboard,
    more_keyboard,
    numbers_keyboard,
    order_keyboard,
    places_keyboard,
    proxy_keyboard,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import ProgressMessage, current_timer, steps_of, working
from bot.resilience import (
    Screen,
    drill_report_text,
    drill_steps,
    drill_text,
    more_text,
    names_result_text,
    outcomes_text,
    plan_text,
    role_icon,
    screen_text,
    settings_line,
)
from bot.stored_message import StoredMessage
from bot.totp_gate import require_totp
from i18n import t
from models.dto import RELAY_EXTERNAL, RELAY_INTERNAL
from services.errors import InvalidOperation, ServiceError
from services.failover_outlook import Facts
from services.fallback import FallbackService
from services.fallback_auto import relay_serves
from services.relay_drill import OP_KIND, DrillRun, RelayDrillService
from services.relay_failover import RelayFailoverService
from services.relay_failover_monitor import report_text
from services.tracked_ops import TrackedOp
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


def _drills(services: Services) -> RelayDrillService:
    drills = getattr(services, "relay_drill", None)
    if drills is None:
        raise ServiceError("учебная проверка не подключена", key="rf_err_unavailable")
    return cast(RelayDrillService, drills)


async def read_screen(services: Services, actor: int) -> Screen:
    """Everything the section shows, from the database and the last health pass: no relay is
    asked and nothing leaves the server."""
    failover = _service(services)
    fallback: FallbackService = failover.fallback
    overview, dns = await failover.overview(actor), await fallback.overview(actor)
    relays = tuple(r for r in await failover.relays_repo.list_all() if r.enabled)
    health, now = getattr(services, "relay_health", None), time.time()
    alive = {r.id: relay_serves(r, relays, health.last_probe(r.id) if health is not None else None, now=now)
             for r in relays if r.external}
    checks, drills = getattr(services, "ru_checks", None), getattr(services, "relay_drill", None)
    start = getattr(services, "failover_start", None)
    facts = Facts(
        relays=relays, view=await fallback.view(), main_ipv4=dns.main_ipv4, names=len(dns.names), dns_ready=overview.dns_ready, alive=alive,
        direct_keys=dns.direct_keys, direct_people=dns.direct_people, proxy=overview.settings.proxy,
        backup=overview.settings.backup and overview.backup_host is not None,
    )
    return Screen(overview, dns, facts, checks=checks.last if checks is not None else None,
                  drill=await drills.last() if drills is not None else None,
                  needs=await start.needs() if start is not None else ())


async def main_screen(services: Services, actor: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    screen = await read_screen(services, actor)
    return screen_text(screen, notice), main_keyboard(screen)


async def more_screen(services: Services, actor: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """«⚙️ Дополнительно»."""
    screen = await read_screen(services, actor)
    return more_text(screen, notice), more_keyboard(screen)


async def _show(callback: CallbackQuery, services: Services, notice: str | None = None) -> None:
    await _edit(callback, *await main_screen(services, _actor(callback), notice))


async def _show_more(callback: CallbackQuery, services: Services, notice: str | None = None) -> None:
    await _edit(callback, *await more_screen(services, _actor(callback), notice))


async def _leave(state: FSMContext | None) -> None:
    """A typed step of the DNS names is over once one of these screens is open."""
    if state is not None and await state.get_state() in AdminFallbackStates.__all_states_names__:
        await state.clear()


async def _progress_edit(message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
    return await safe_edit_message_text(message, text, reply_markup=reply_markup)  # type: ignore[arg-type]


async def _relays_progress(callback: CallbackQuery, services: Services, title: str) -> ProgressMessage:
    """One step per relay, in the order the service takes them: external ones first."""
    overview = await _service(services).overview(_actor(callback))
    return ProgressMessage(
        callback.message, title,
        steps_of([(r.name, f"{role_icon(r)} {r.name}") for r in (*overview.external, *overview.internal)]), edit=_progress_edit,
    )


# ── the screens ───────────────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:ft")
async def resilience_panel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await _leave(state)
        await safe_callback_answer(callback)
        await _show(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:more")
async def resilience_more(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await _leave(state)
        await safe_callback_answer(callback)
        await _show_more(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── where the relays stand ────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:ft:loc")
async def places(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        overview = await _service(services).overview(_actor(callback))
        relays = sorted((*overview.internal, *overview.external, *(r for r, _ in overview.unknown)), key=lambda r: r.id)
        await _edit(callback, t("rf_roles_text"), places_keyboard(relays))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:loc:\d{1,9}:[ie]$"))
async def place_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🏠 в РФ» / «🌍 за рубежом»: with the failover on, the relay is set up for its new place."""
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


@router.callback_query(F.data == "admin:ft:on")
async def failover_plan(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        service = _service(services)
        plan = await service.plan(_actor(callback))
        # Nothing to switch on yet: after «⏹ Выключить» the button lets the bot do it by itself later.
        nothing = plan.problem is not None and not service.config.off
        markup = back_keyboard() if nothing else confirm_keyboard(t("btn_rf_on_ok"), "admin:ft:on:ok")
        await _edit(callback, plan_text(plan, service.config), markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:off")
async def failover_off_confirm(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        await _edit(callback, t("rf_off_confirm"), confirm_keyboard(t("btn_rf_off_ok"), "admin:ft:off:ok"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:(on|off):ok$"))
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
        on = callback.data == "admin:ft:on:ok"
        service = _service(services)
        if on and service.config.off and (await service.plan(_actor(callback))).problem is not None:
            await service.allow(_actor(callback))
            await _show(callback, services, t("rf_auto_allowed"))
            return
        view = await _relays_progress(callback, services, t("rf_progress_on") if on else t("rf_progress_off"))
        keys = {step.key for step in view.steps}

        async def on_progress(relay: str, step_state: str) -> None:
            if relay in keys:
                view.set(relay, step_state)
                await view.push(force=True)

        await view.open()
        run = service.enable if on else service.disable
        outcomes = await view.run(run(_actor(callback), on_progress=on_progress))
        await _show(callback, services, outcomes_text(outcomes))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:ret:\d{1,9}$"))
async def return_confirm(callback: CallbackQuery, services: Services) -> None:
    """«↩️ …: вернуть на main»: which relay."""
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
                    confirm_keyboard(t("btn_rf_return"), f"admin:ft:ret:{relay_id}:ok"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:ret:\d{1,9}:ok$"))
async def return_main(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, t("ft_title"), t("rf_step_return"), handled=(ServiceError,)):
                relay = await _service(services).return_main(_actor(callback), int(callback.data.split(":")[3]))
        except ServiceError as exc:
            # Main is still dead for the relay: it refused and stays where it is.
            await _show(callback, services, f"❌ {h(service_error_text(exc))}")
            return
        await _show(callback, services, t("rf_returned", name=code(relay.name)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the thresholds and the order ──────────────────────────────────────────────


@router.callback_query(F.data == "admin:ft:num")
async def numbers(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        config = (await _service(services).overview(_actor(callback))).settings
        await _edit(callback, "\n".join([t("rf_numbers_text"), "", settings_line(config)]), numbers_keyboard(config))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:num:(fails|window|interval|back):\d{1,6}$"))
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


@router.callback_query(F.data == "admin:ft:ord")
async def order(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        overview = await _service(services).overview(_actor(callback))
        await _edit(callback, t("rf_order_text"), order_keyboard(overview.external))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:up:\d{1,9}$"))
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


@router.callback_query(F.data == "admin:ft:px")
async def proxy_panel(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        try:
            await _proxy_screen(callback, services)
        except ServiceError as exc:
            # No domain, no DNS token, every name taken: the reason instead of a dead button.
            await _show_more(callback, services, f"❌ {h(service_error_text(exc))}")
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:px:(on|off)$"))
async def proxy_switch(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The proxies' links through an internal relay, or back on main."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        await safe_callback_answer(callback)
        service = _service(services)
        if callback.data == "admin:ft:px:off":
            async with working(callback.message, t("rf_progress_proxy_off"), t("rf_step_proxy_off")):
                await service.proxy_off(_actor(callback))
            await _proxy_screen(callback, services, t("rf_proxy_off_done"))
            return
        view = ProgressMessage(callback.message, t("rf_progress_proxy"),
                               steps_of([(key, t(f"rf_step_{key}")) for key in ("ports", "dns", "links")]), edit=_progress_edit)

        async def on_progress(step: str, step_state: str) -> None:
            view.set(step, step_state)
            await view.push(force=True)

        await view.open()
        try:
            name = await view.run(service.proxy_on(_actor(callback), on_progress=on_progress))
        except ServiceError as exc:
            view.fail_running()
            await view.finish(t("rf_proxy_failed", error=h(service_error_text(exc))), back_keyboard(MORE))
            return
        await _proxy_screen(callback, services, t("rf_proxy_on_done", name=code(name)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:bk(:ok)?$"))
async def backup_toggle(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Off at once; on (``:ok``) only after the screen that says what a relay can do with it."""
    try:
        if not await _guard(callback, services):
            return
        on = callback.data == "admin:ft:bk:ok"
        if not on and not _service(services).config.backup:
            await safe_callback_answer(callback)
            await _edit(callback, t("rf_backup_confirm") + "\n\n" + t("rf_backup_risk"),
                        confirm_keyboard(t("btn_rf_backup_turn_on"), "admin:ft:bk:ok", cancel=MORE))
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        await safe_callback_answer(callback)
        service = _service(services)
        relays = [(step.key, step.title) for step in (await _relays_progress(callback, services, "")).steps]
        async with working(callback.message, t("rf_progress_backup"), relays if on and relays else t("rf_step_backup_off")) as view:

            async def on_progress(relay: str, step_state: str) -> None:
                if any(step.key == relay for step in view.steps):
                    view.set(relay, step_state)

            outcomes = await service.set_backup(_actor(callback), on, on_progress=on_progress)
        failed = [o for o in outcomes if not o.ok]
        if on and service.backup_host is None:
            notice = t("rf_backup_on_waits")  # the screen below says what for
        else:
            notice = t("rf_backup_on_done", host=code(service.backup_host or "—")) if on else t("rf_backup_off_done")
        await _show_more(callback, services, "\n".join([notice, *([outcomes_text(outcomes)] if failed else [])]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the checks and the names of a dead relay ──────────────────────────────────


@router.callback_query(F.data == "admin:ft:chk")
async def check_now(callback: CallbackQuery, services: Services) -> None:
    """«🔍 Проверить из РФ»: both URLs and every way to the keys, from an internal relay."""
    try:
        if not await _guard(callback, services):
            return
        checks = getattr(services, "ru_checks", None)
        if checks is None:
            raise ServiceError("роли relay не подключены", key="rf_err_unavailable")
        await safe_callback_answer(callback)
        async with working(callback.message, t("rf_ru_run_title"), t("rf_step_check")):
            report = await checks.run()
        await _edit(callback, report_text(report) if report is not None else t("rf_ru_nobody"),
                    checks_keyboard(cert=report is not None and report.cert_refused))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:home:\d{1,9}$"))
async def names_home(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«↩️ Вернуть имена»: what the bot moved off a dead relay points at it again."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        await safe_callback_answer(callback)
        async with working(callback.message, t("ft_title"), t("rf_step_names")):
            moved, failed = await _service(services).return_names(_actor(callback), int(callback.data.rsplit(":", 1)[1]))
        await _show(callback, services, names_result_text(moved, failed))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🧪 Учебная проверка» (services/relay_drill.py) ────────────────────────────


@router.callback_query(F.data == "admin:ft:drill")
async def drill_panel(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        drills = _drills(services)
        options = await drills.options(_actor(callback))
        await _edit(callback, drill_text(options, await drills.last()), drill_keyboard(options))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:drill:\d{1,9}:\d{1,9}$"))
async def drill_plan(callback: CallbackQuery, services: Services) -> None:
    """What happens to whom, before «✅ Начать»."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        relay_id, spare_id = (int(part) for part in callback.data.split(":")[3:5])
        option = next((o for o in await _drills(services).options(_actor(callback))
                       if o.relay.id == relay_id and o.spare is not None and o.spare.id == spare_id), None)
        if option is None or option.spare is None:
            raise InvalidOperation("кнопка устарела", key="action_stale")
        await safe_callback_answer(callback)
        await _edit(callback, t("drill_confirm", name=code(option.relay.name), spare=code(option.spare.name)),
                    confirm_keyboard(t("btn_drill_ok"), f"admin:ft:drill:{relay_id}:{spare_id}:ok"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:drill:\d{1,9}:\d{1,9}:ok$"))
async def drill_start(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The drill, followed in this message. It is stored first: a bot restarted half-way shows
    its end, and the relay comes back without the bot."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_failover"):
            return
        assert callback.data is not None
        actor, (relay_id, spare_id) = _actor(callback), (int(part) for part in callback.data.split(":")[3:5])
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, t("drill_title"), t("drill_step_ready"), handled=(Exception,)):
                run = await _drills(services).begin(actor, relay_id, spare_id)
            await run_drill(services, actor, run, StoredMessage(callback.message))
        except Exception as exc:
            await show_callback_error(callback, exc, back_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _op(actor: int, run: DrillRun, screen: StoredMessage) -> TrackedOp:
    return TrackedOp(kind=OP_KIND, target=str(run.relay_id), started_at=run.started_at, initiator=actor, chat_id=screen.chat_id,
                     message_id=screen.message_id, data={"spare": run.spare_id, "previous": run.previous, **run.data})


async def run_drill(services: Services, actor: int, run: DrillRun, screen: StoredMessage, *, resumed: bool = False) -> None:
    """One drill on *screen*, from the command (or, *resumed*, from where it is) to the report."""
    drills, ops = _drills(services), getattr(services, "tracked_ops", None)
    relays = {r.id: r.name for r in await _service(services).relays_repo.list_all()}
    view = ProgressMessage(None, t("drill_title"), steps_of(drill_steps(relays.get(run.relay_id, "?"), relays.get(run.spare_id, "?"))),
                           edit=screen.edit, frame=screen.frame)

    async def store() -> None:
        if ops is not None:
            await ops.put(_op(actor, run, screen))

    screen.on_move = store
    seen = dict(run.data)

    async def on_progress(step: str, step_state: str, percent: int | None) -> None:
        nonlocal seen
        view.set(step, step_state, share=percent)
        if run.data != seen:
            seen = dict(run.data)
            await store()
        await view.push()

    await store()
    try:
        await view.open()
        report = await view.run(drills.run(actor, run, timer=current_timer(), stop=ops.stop_event if ops is not None else None,
                                           on_progress=on_progress, resumed=resumed))
        await screen.edit(None, drill_report_text(report), reply_markup=back_keyboard())
    except Exception:
        # Refused, or not to be followed. The bot's own stop (CancelledError) leaves it stored.
        if ops is not None:
            await ops.drop(OP_KIND, str(run.relay_id))
        raise
    if ops is not None:
        await ops.drop(OP_KIND, str(run.relay_id))


async def resume_drill(bot: Any, services: Services, op: TrackedOp) -> None:
    """After the bot's restart: the drill *op* is followed to its end in its own message."""
    spare, previous = op.data.get("spare"), op.data.get("previous")
    if not op.target.isdigit() or type(spare) is not int:
        await services.tracked_ops.drop(OP_KIND, op.target)  # type: ignore[union-attr]
        return
    run = DrillRun(int(op.target), spare, op.started_at, previous=previous if type(previous) is int else None,
                   data={key: True for key in ("switched", "traffic") if op.data.get(key) is True})
    screen = StoredMessage(bot=bot, chat_id=op.chat_id if op.chat_id is not None else op.initiator, message_id=op.message_id)
    try:
        await run_drill(services, op.initiator, run, screen, resumed=True)
    except ServiceError as exc:
        logger.warning("The drill of relay %s cannot be followed after the restart: %s", op.target, exc)
        await screen.edit(None, t("drill_bad_resume", error=h(service_error_text(exc))), reply_markup=back_keyboard())


def install_drill_resumer(bot: Any, services: Services) -> None:
    """Register :func:`resume_drill` with services.tracked_ops (bot/app.py)."""
    ops = getattr(services, "tracked_ops", None)
    if ops is None:
        return

    async def resume(op: TrackedOp) -> None:
        await resume_drill(bot, services, op)

    ops.register(OP_KIND, resume)


# ── old buttons ───────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^admin:(ft|fb|rf)(:|$)"))
async def stale_resilience_callback(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A button of «Режим фолбэка» or «Роли и failover» in the history of the chat, or a damaged
    one: this screen, and nothing changes. This router comes after bot/handlers/admin_fallback.py."""
    try:
        if not await _guard(callback, services):
            return
        await _leave(state)
        await safe_callback_answer(callback, t("ft_old_button") if not (callback.data or "").startswith("admin:ft") else t("action_stale"))
        await _show(callback, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)
