"""«🛡 Отказоустойчивость» → «⚙️ Дополнительно»: the DNS names the bot switches
(docs/failover.md «The DNS names»).

Where they point — at main, or at a spare server, the first living relay abroad, which the bot
chooses itself — and the switch by hand in both directions. The addresses, the origin, the DNS
API token, the set and the two settings (direct links' host, the subscription's
``fallback-url``); a preflight that changes nothing. The section's own screens, and the one
button that switches everything on: bot/handlers/admin_resilience.py.

SUPERADMIN only — every handler checks it and the service checks it again. Every
change is a dangerous action behind the TOTP gate; a typed step checks the
elevation again before it acts. The DNS API token is typed into the chat: that
message is deleted the moment it is read, whatever it holds, and the token is
never echoed back (services/fallback.py, adapters/cloudflare_dns.py).
"""

from __future__ import annotations

import logging
from typing import cast

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot import input_prompt
from bot.container import Services
from bot.fallback import (
    candidates_text,
    failure_keys,
    names_text,
    origin_line,
    preflight_text,
    proxy_notice_text,
    report_text,
    setup_step_title,
    switch_step_titles,
    token_line,
)
from bot.fsm.states import AdminFallbackStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text, show_callback_error
from bot.handlers import admin_ipchange
from bot.handlers.admin_resilience import main_screen, more_screen
from bot.keyboards.admin_fallback import (
    back_keyboard,
    cancel_keyboard,
    candidates_keyboard,
    confirm_keyboard,
    fix_keyboard,
    name_tag,
    names_keyboard,
    origin_keyboard,
    proxy_notice_keyboard,
    result_keyboard,
    token_keyboard,
)
from bot.messages import add_ok, safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import ProgressMessage, steps_of, working
from bot.totp_gate import require_totp, still_elevated
from i18n import t
from services.errors import InvalidOperation, NotFound, ServiceError
from models.dto import RecipientFilter
from services.fallback import FallbackOverview, FallbackService
from services.notices import with_ok
from services.proxy_endpoint import PROXY_KINDS
from services.relay_failover import RelayFailoverService
from services.relays import host_is_ipv4
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)

# Typed steps: state → (prompt key, what the service does with the text).
_ADDRESS_STATES = {"main": AdminFallbackStates.main_ipv4, "spare": AdminFallbackStates.spare_ipv4}


def _service(services: Services) -> FallbackService:
    fallback = getattr(services, "fallback", None)
    if fallback is None:
        raise ServiceError("отказоустойчивость не подключена", key="fb_err_unavailable")
    return cast(FallbackService, fallback)


def _failover(services: Services) -> RelayFailoverService:
    failover = getattr(services, "relay_failover", None)
    if failover is None:
        raise ServiceError("роли relay не подключены", key="rf_err_unavailable")
    return cast(RelayFailoverService, failover)


def _message(callback: CallbackQuery) -> Message:
    return cast(Message, callback.message)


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


async def _edit(callback: CallbackQuery, screen: tuple[str, InlineKeyboardMarkup]) -> None:
    text, markup = screen
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _show(callback: CallbackQuery, services: Services, notice: str | None = None) -> None:
    assert callback.from_user is not None
    await _edit(callback, await main_screen(services, callback.from_user.id, notice))


async def _leave(state: FSMContext) -> None:
    current = await state.get_state()
    if current is not None and current in AdminFallbackStates.__all_states_names__:
        await state.clear()


def _spare_id(overview: FallbackOverview) -> int | None:
    return overview.spare.id if overview.spare is not None else None


# ── the screen ────────────────────────────────────────────────────────────────


@router.callback_query(F.data == "admin:ft:pf")
async def fallback_preflight(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await safe_callback_answer(callback)
        fallback = _service(services)
        async with working(callback.message, t("ft_title"), t("fb_step_preflight")):
            preflight = await fallback.preflight(callback.from_user.id)
        overview = await fallback.overview(callback.from_user.id)
        keys = [item.key for item in preflight.items if not item.ok]
        await safe_edit_message_text(
            callback.message, preflight_text(preflight), reply_markup=fix_keyboard(keys, spare_id=_spare_id(overview))
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _progress_edit(message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
    """bot/progress.py's edit through this module's ``safe_edit_message_text``."""
    return await safe_edit_message_text(message, text, reply_markup=reply_markup)  # type: ignore[arg-type]


_TITLES = {"go": "fb_progress_on", "back": "fb_progress_off", "retry": "fb_progress_retry"}


def _switch_progress(callback: CallbackQuery, action: str) -> ProgressMessage:
    return ProgressMessage(callback.message, t(_TITLES[action]), steps_of(switch_step_titles()), edit=_progress_edit)


@router.callback_query(F.data.regexp(r"^admin:ft:(go|back)$"))
async def fallback_confirm(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The names to a spare server (go) or back to main (back): the plan (every step ⚪) and
    «✅ Да». «go» with an empty set opens the names to switch with — never a silent refusal (C4)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        action = callback.data.rsplit(":", 1)[1]
        fallback = _service(services)
        overview = await fallback.overview(callback.from_user.id)
        await safe_callback_answer(callback)
        if action == "go" and not await fallback.configured():
            await safe_edit_message_text(
                callback.message, t("fb_on_not_configured"),
                reply_markup=fix_keyboard(["fb_err_not_configured"], spare_id=None),
            )
            return
        if action == "go" and not overview.names:
            await _edit(callback, await _candidates_screen(services, callback.from_user.id, state, ctx="o"))
            return
        if action == "go":
            text = t(
                "fb_confirm_on", count=len(overview.names), spare=h(overview.spare.name if overview.spare else "—"),
                ip=code(overview.spare_ipv4 or "—"),
            )
        else:
            text = t("fb_confirm_off", count=len(overview.names), ip=code(overview.main_ipv4 or "—"))
        plan = _switch_progress(callback, action)
        plan.footer = text
        await plan.show_plan(confirm_keyboard(action))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _run_switch(callback: CallbackQuery, services: Services, action: str) -> None:
    """THE switch with its progress (D) — then the report and, for a refusal, the cause and the
    button that removes it (C4)."""
    assert callback.from_user is not None
    fallback = _service(services)
    actor = callback.from_user.id
    view = _switch_progress(callback, action)
    keys = {step.key for step in view.steps}

    async def on_progress(step: str, step_state: str, done: int | None, total: int | None) -> None:
        if step not in keys:
            return
        view.set(step, step_state, done=done, total=total)
        await view.push()

    run = {"go": fallback.enable, "back": fallback.disable, "retry": fallback.repeat}[action]
    view.start("preflight")
    await view.open()
    try:
        report = await view.run(run(actor, on_progress=on_progress))
    except ServiceError as exc:
        view.fail_running()
        overview = await fallback.overview(actor)
        await view.finish(t("fb_switch_failed", error=h(service_error_text(exc))),
                          fix_keyboard([exc.key or ""], spare_id=_spare_id(overview)))
        return
    if not report.started:
        view.set("preflight", "fail")
        overview = await fallback.overview(actor)
        await view.finish(report_text(report), fix_keyboard(failure_keys(report), spare_id=_spare_id(overview)))
        return
    if report.complete:
        view.complete()
    await view.finish(report_text(report), result_keyboard(partial=not report.complete, notice=bool(await fallback.proxy_notice())))


@router.callback_query(F.data.regexp(r"^admin:ft:(go:ok|back:ok|retry)$"))
async def fallback_switch(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        if not await require_totp(callback, state, services, action="fallback_switch"):
            return
        await safe_callback_answer(callback)
        action = callback.data.split(":")[2]
        await _run_switch(callback, services, action)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «📣 Разослать новую ссылку»: the proxies a switch moved (docs/proxy.md) ─────


def _proxy_filter(kinds: tuple[str, ...]) -> RecipientFilter:
    return RecipientFilter.create(protocols=[PROXY_KINDS[kind].value for kind in kinds if kind in PROXY_KINDS])


@router.callback_query(F.data == "admin:ft:pxn")
async def fallback_proxy_notice(callback: CallbackQuery, services: Services) -> None:
    """The broadcast's confirmation: who gets it (the users with an active access of a
    proxy that moved) and exactly what they get. Optional — never sent by itself."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        fallback = _service(services)
        kinds = await fallback.proxy_notice()
        await safe_callback_answer(callback)
        if not kinds:
            await _show(callback, services, t("fb_proxy_notice_none"))
            return
        count = await services.announcements.count_recipients(callback.from_user.id, recipient_filter=_proxy_filter(kinds))
        text = "\n".join([
            t("fb_proxy_notice_confirm", count=count), "", proxy_notice_text(kinds, fallback.endpoints),
        ])
        await safe_edit_message_text(callback.message, text, reply_markup=proxy_notice_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:pxn:ok")
async def fallback_proxy_notice_send(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    """The broadcast, through the announcements (their ledger and their resume): the
    message below is posted here and copied to every recipient as it is."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        if not await require_totp(callback, state, services, action="fallback_proxy_notice"):
            return
        fallback = _service(services)
        kinds = await fallback.proxy_notice()
        if not kinds:
            await safe_callback_answer(callback)
            await _show(callback, services, t("fb_proxy_notice_none"))
            return
        await safe_callback_answer(callback)
        async with working(callback.message, t("announce_run_title"), [("send", t("announce_step_send"))]) as view:
            source = await bot.send_message(callback.message.chat.id, proxy_notice_text(kinds, fallback.endpoints))
            result = await services.announcements.send_to_all(
                actor_user_id=callback.from_user.id, bot=bot, from_chat_id=callback.message.chat.id,
                message_id=source.message_id, recipient_filter=_proxy_filter(kinds), on_stage=view.stage,
            )
        await fallback.clear_proxy_notice(callback.from_user.id)
        if not result.failed:
            # Only now: «✅ Ок» would delete what is still to be copied, to the rest of the recipients
            # and by «Повторить» to those it failed for (bot/handlers/admin.py adds the button then).
            await add_ok(bot, callback.message.chat.id, source.message_id)
        await _show(callback, services, t("fb_proxy_notice_sent", total=result.total, success=result.success,
                                          failed=result.failed))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:pxn:no")
async def fallback_proxy_notice_skip(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await _service(services).clear_proxy_notice(callback.from_user.id)
        await safe_callback_answer(callback)
        await _show(callback, services, t("fb_proxy_notice_skipped"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:subfb")
async def fallback_sub_header(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        if not await require_totp(callback, state, services, action="fallback_settings"):
            return
        fallback = _service(services)
        overview = await fallback.overview(callback.from_user.id)
        on = await fallback.set_sub_fallback_url(callback.from_user.id, not overview.sub_fallback_url)
        await safe_callback_answer(callback)
        notice = t("fb_sub_header_switched_on") if on else t("fb_sub_header_switched_off")
        if on and overview.spare is not None and host_is_ipv4(overview.spare.host):
            notice += "\n" + t("fb_sub_header_ip_warning")
        await _edit(callback, await more_screen(services, callback.from_user.id, notice))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the candidates: «Включить» with an empty set, and the setup (C1, C4) ──────

_UNCHECKED = {"o": "fb_unchecked_on", "s": "fb_unchecked_setup"}


async def _unchecked(state: FSMContext | None, ctx: str) -> list[str]:
    if state is None:
        return []
    value = (await state.get_data()).get(_UNCHECKED[ctx])
    return [str(v) for v in value] if isinstance(value, list) else []


async def _candidates_screen(
    services: Services, actor: int, state: FSMContext | None, *, ctx: str, notice: str | None = None
) -> tuple[str, InlineKeyboardMarkup]:
    fallback = _service(services)
    candidates = await fallback.explained_candidates(actor)
    unchecked = await _unchecked(state, ctx)
    if ctx == "o":
        title = t("fb_cand_title_on")
        markup = candidates_keyboard(candidates, unchecked, ctx="o", confirm_text=t("btn_fb_on_with_names"),
                                     confirm_data="admin:ft:go:names")
    else:
        title = f"{setup_step_title(3)}\n{t('fb_cand_title_setup')}"
        markup = candidates_keyboard(candidates, unchecked, ctx="s", confirm_text=t("btn_fb_cand_add"),
                                     confirm_data="admin:ft:setup:names:ok", skip_data="admin:ft:setup:pf")
    text = candidates_text(title, candidates, unchecked)
    return (f"{notice}\n\n{text}" if notice else text), markup


async def _selected(services: Services, actor: int, state: FSMContext | None, ctx: str) -> list[str]:
    unchecked = set(await _unchecked(state, ctx))
    return [c.name for c in await _service(services).explained_candidates(actor) if name_tag(c.name) not in unchecked]


@router.callback_query(F.data.regexp(r"^admin:ft:cand:(o|s):[0-9a-f]{10}$"))
async def fallback_candidate_toggle(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        _, _, _, ctx, tag = callback.data.split(":")
        unchecked = await _unchecked(state, ctx)
        unchecked = [u for u in unchecked if u != tag] if tag in unchecked else [*unchecked, tag]
        await state.update_data({_UNCHECKED[ctx]: unchecked})
        await safe_callback_answer(callback)
        await _edit(callback, await _candidates_screen(services, callback.from_user.id, state, ctx=ctx))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:go:names")
async def fallback_on_with_names(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Move these names» (btn_fb_on_with_names): the checked candidates join the set, and the SAME
    action goes on — the switch, without a detour through the screen (C4)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        if not await require_totp(callback, state, services, action="fallback_switch"):
            return
        actor = callback.from_user.id
        names = await _selected(services, actor, state, "o")
        if not names:
            await safe_callback_answer(callback, t("fb_cand_nothing_checked"), show_alert=True)
            return
        try:
            await _service(services).add_names(actor, names)
        except InvalidOperation as exc:
            await safe_callback_answer(callback)
            await _edit(callback, await _candidates_screen(
                services, actor, state, ctx="o", notice=t("fb_switch_failed", error=h(service_error_text(exc)))
            ))
            return
        await state.update_data({_UNCHECKED["o"]: []})
        await safe_callback_answer(callback)
        await _run_switch(callback, services, "go")
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🧭 Настроить имена»: token → origin → names → preflight (C1) ─────────────


async def _setup_screen(services: Services, actor: int, state: FSMContext, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup] | None:
    """The next step of the setup; None — the token step (asked by a message)."""
    fallback = _service(services)
    overview = await fallback.overview(actor)
    prefix = f"{notice}\n\n" if notice else ""
    if not overview.token_set:
        return None
    if overview.origin is None:
        return prefix + f"{setup_step_title(2)}\n{_origin_prompt(fallback)}", origin_keyboard(fallback.suggest_origin())
    if not overview.names:
        return await _candidates_screen(services, actor, state, ctx="s", notice=notice)
    preflight = await fallback.preflight(actor)
    keys = [item.key for item in preflight.failures]
    text = f"{setup_step_title(4)}\n{preflight_text(preflight)}\n\n" + (
        t("fb_setup_done") if preflight.passed else t("fb_setup_fix")
    )
    return prefix + text, fix_keyboard(keys, spare_id=_spare_id(overview))


async def _setup_show(callback: CallbackQuery, services: Services, state: FSMContext, notice: str | None = None) -> None:
    assert callback.from_user is not None
    async with working(callback.message, setup_step_title(4), t("fb_step_preflight")):
        screen = await _setup_screen(services, callback.from_user.id, state, notice)
    if screen is None:
        await _ask_token(callback, state, setup=True)
        return
    await _edit(callback, screen)


@router.callback_query(F.data.in_({"admin:ft:setup", "admin:ft:setup:pf"}))
async def fallback_setup(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        if not await require_totp(callback, state, services, action="fallback_settings"):
            return
        await safe_callback_answer(callback)
        if callback.data.endswith(":pf"):
            overview = await _service(services).overview(callback.from_user.id)
            async with working(callback.message, setup_step_title(4), t("fb_step_preflight")):
                preflight = await _service(services).preflight(callback.from_user.id)
            text = f"{setup_step_title(4)}\n{preflight_text(preflight)}\n\n" + (
                t("fb_setup_done") if preflight.passed else t("fb_setup_fix")
            )
            await safe_edit_message_text(callback.message, text, reply_markup=fix_keyboard(
                [item.key for item in preflight.failures], spare_id=_spare_id(overview)))
            return
        await _setup_show(callback, services, state)
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _origin_prompt(fallback: FallbackService) -> str:
    return t("fb_ask_origin", suggestion=code(fallback.suggest_origin() or "origin.example.net"))


def _origin_steps() -> list[tuple[str, str]]:
    return [("dns", t("fb_step_dns")), ("verify", t("fb_step_verify"))]


async def _set_origin(services: Services, actor: int, name: str, view: ProgressMessage) -> tuple[str, bool]:
    """The origin written and checked (:func:`_origin_steps`); the relays go to it in the background."""
    try:
        origin = await _failover(services).set_origin(actor, name, on_stage=view.stage)
    except ServiceError as exc:
        return t("fb_origin_failed", error=h(service_error_text(exc))), False
    return t(
        "fb_origin_saved", origin=code(origin.name), ip=code(origin.main_ipv4),
        created=t("fb_origin_record_created") if origin.created_record else t("fb_origin_record_checked"),
    ), True


@router.callback_query(F.data.regexp(r"^admin:ft:origin(:sug|:type)?$"))
async def fallback_origin(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The origin: the name every relay reaches main by. ``origin.<zone>`` is offered, one tap."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        if not await require_totp(callback, state, services, action="fallback_origin"):
            return
        fallback = _service(services)
        suggestion = fallback.suggest_origin()
        if callback.data.endswith(":type"):
            await _ask(callback, state, AdminFallbackStates.origin, t("fb_ask_origin_typed"), cancel_keyboard())
            return
        await _leave(state)
        if not callback.data.endswith(":sug"):
            overview = await fallback.overview(callback.from_user.id)
            await safe_callback_answer(callback)
            await safe_edit_message_text(callback.message, f"{origin_line(overview)}\n\n{_origin_prompt(fallback)}", reply_markup=origin_keyboard(suggestion))
            return
        if suggestion is None:
            await safe_callback_answer(callback, t("action_stale"), show_alert=True)
            return
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, t("fb_origin_title"), _origin_steps(), handled=(Exception,)) as view:
                notice, ok = await _set_origin(services, callback.from_user.id, suggestion, view)
                screen = await _after_origin(services, callback.from_user.id, state, notice, ok)
            await _edit(callback, screen)
        except Exception as exc:
            await show_callback_error(callback, exc, origin_keyboard(suggestion))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _after_origin(services: Services, actor: int, state: FSMContext, notice: str, ok: bool) -> tuple[str, InlineKeyboardMarkup]:
    """The setup goes on where it is not finished; else «⚙️ Дополнительно»."""
    fallback = _service(services)
    if not ok:
        screen: tuple[str, InlineKeyboardMarkup] | None = (notice, origin_keyboard(fallback.suggest_origin()))
    elif (await fallback.overview(actor)).names:
        screen = await more_screen(services, actor, notice)
    else:
        screen = await _setup_screen(services, actor, state, notice)
    return screen or (notice, back_keyboard())


@router.callback_query(F.data == "admin:ft:setup:names:ok")
async def fallback_setup_names(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        if not await require_totp(callback, state, services, action="fallback_settings"):
            return
        actor = callback.from_user.id
        names = await _selected(services, actor, state, "s")
        if not names:
            await safe_callback_answer(callback, t("fb_cand_nothing_checked"), show_alert=True)
            return
        try:
            await _service(services).add_names(actor, names)
        except InvalidOperation as exc:
            await safe_callback_answer(callback)
            await _edit(callback, await _candidates_screen(
                services, actor, state, ctx="s", notice=h(service_error_text(exc))))
            return
        await state.update_data({_UNCHECKED["s"]: []})
        await safe_callback_answer(callback, t("fb_name_added"))
        await _setup_show(callback, services, state, t("fb_setup_names_added", count=len(names)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the failover set ──────────────────────────────────────────────────────────


async def _names_screen(services: Services, actor: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    fallback = _service(services)
    overview = await fallback.overview(actor)
    candidates = await fallback.candidates(actor)
    text = names_text(overview, candidates)
    if notice:
        text = f"{notice}\n\n{text}"
    return text, names_keyboard(overview, candidates)


@router.callback_query(F.data == "admin:ft:names")
async def fallback_names(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await _leave(state)
        await safe_callback_answer(callback)
        await _edit(callback, await _names_screen(services, callback.from_user.id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:nadd:[0-9a-f]{10}$"))
async def fallback_name_add_suggested(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        if not await require_totp(callback, state, services, action="fallback_settings"):
            return
        actor = callback.from_user.id
        fallback = _service(services)
        tag = callback.data.rsplit(":", 1)[1]
        match = [name for name in await fallback.candidates(actor) if name_tag(name) == tag]
        if not match:
            await safe_callback_answer(callback, t("action_stale"), show_alert=True)
        else:
            try:
                await fallback.add_name(actor, match[0])
                await safe_callback_answer(callback, t("fb_name_added"))
            except InvalidOperation as exc:
                await safe_callback_answer(callback, service_error_text(exc), show_alert=True)
        await _edit(callback, await _names_screen(services, actor))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:nrm:\d+$"))
async def fallback_name_remove(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        if not await require_totp(callback, state, services, action="fallback_settings"):
            return
        actor = callback.from_user.id
        try:
            removed = await _service(services).remove_name(actor, int(callback.data.rsplit(":", 1)[1]))
            await safe_callback_answer(callback, t("fb_name_removed", name=removed.name))
        except (InvalidOperation, NotFound) as exc:
            await safe_callback_answer(callback, service_error_text(exc), show_alert=True)
        await _edit(callback, await _names_screen(services, actor))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── typed steps ───────────────────────────────────────────────────────────────


async def _ask(
    callback: CallbackQuery, state: FSMContext, target: object, prompt: str,
    markup: InlineKeyboardMarkup | None = None, **data: object,
) -> None:
    await state.set_state(target)  # type: ignore[arg-type]
    if data:
        await state.update_data(dict(data))
    await safe_callback_answer(callback)
    input_prompt.replaces(callback.message)
    await _message(callback).answer(prompt, reply_markup=markup or cancel_keyboard())


@router.callback_query(F.data == "admin:ft:nnew")
async def fallback_name_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="fallback_settings"):
            return
        await _ask(callback, state, AdminFallbackStates.name, t("fb_ask_name"), cancel_keyboard("admin:ft:names"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:ft:addr:(main|spare)$"))
async def fallback_address(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        if not await require_totp(callback, state, services, action="fallback_settings"):
            return
        which = callback.data.rsplit(":", 1)[1]
        await _ask(callback, state, _ADDRESS_STATES[which], t(f"fb_ask_{which}_ipv4"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:direct")
async def fallback_direct(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🔗 Host прямых ссылок» is «🌐 Смена IP → 🔗 Ссылки на DNS-имя» — ONE way: the switch
    changes every direct link, so it is a confirmed step there (the names the bot rewrites,
    the impact, the owners of standalone keys told at once), never a typed value here."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await state.clear()
        text, markup = await admin_ipchange.links_view(services, callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:token")
async def fallback_token(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await _leave(state)
        overview = await _service(services).overview(callback.from_user.id)
        text = t("fb_token_screen", path=code(str(_service(services).token_file.path)))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, f"{text}\n\n{token_line(overview)}", reply_markup=token_keyboard(overview.token_set))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _ask_token(callback: CallbackQuery, state: FSMContext, *, setup: bool) -> None:
    """The DNS API token step (the setup's step 1, or «✏️ Задать токен»)."""
    prompt = f"{setup_step_title(1)}\n{t('fb_ask_token')}" if setup else t("fb_ask_token")
    await _ask(callback, state, AdminFallbackStates.token, prompt,
               cancel_keyboard("admin:ft:more" if setup else "admin:ft:token"), setup=setup)


@router.callback_query(F.data == "admin:ft:tok:set")
async def fallback_token_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="fallback_token"):
            return
        await _ask_token(callback, state, setup=False)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "admin:ft:tok:del")
async def fallback_token_delete(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        if not await require_totp(callback, state, services, action="fallback_token"):
            return
        removed = await _service(services).delete_token(callback.from_user.id)
        await safe_callback_answer(callback, t("fb_token_deleted") if removed else t("fb_token_none"))
        await _edit(callback, await more_screen(services, callback.from_user.id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _typed(message: Message, state: FSMContext, services: Services) -> int | None:
    """The common start of a typed step: guard, elevation still fresh. The actor, or None."""
    if not await _guard_message(message, services):
        return None
    assert message.from_user is not None
    if not await still_elevated(services, message.from_user.id):
        await state.clear()
        await message.answer(t("relay_reauth"), reply_markup=back_keyboard())
        return None
    return message.from_user.id


async def _done(message: Message, state: FSMContext, services: Services, actor: int, notice: str) -> None:
    """A typed setting is saved: back to «⚙️ Дополнительно» with the notice."""
    await state.clear()
    text, markup = await more_screen(services, actor, notice)
    await message.answer(text, reply_markup=markup)


def _retry_screen(exc: ServiceError, cancel: str = "admin:ft:more") -> tuple[str, InlineKeyboardMarkup]:
    return f"{h(service_error_text(exc))}\n{t('relay_try_again')}", cancel_keyboard(cancel)


async def _retry(message: Message, exc: ServiceError, cancel: str = "admin:ft:more") -> None:
    text, markup = _retry_screen(exc, cancel)
    await message.answer(text, reply_markup=markup)


@router.message(AdminFallbackStates.token)
async def fallback_token_input(message: Message, state: FSMContext, services: Services) -> None:
    """The DNS API token: the message goes away FIRST, whatever it holds."""
    raw = message.text or ""
    try:
        await message.delete()
    except Exception:
        logger.warning("Fallback: the message with the DNS API token could not be deleted — delete it by hand")
        input_prompt.keep(await message.answer(t("fb_token_delete_by_hand"), reply_markup=with_ok()))
    try:
        actor = await _typed(message, state, services)
        if actor is None:
            return
        setup = bool((await state.get_data()).get("setup"))
        fallback = _service(services)
        async with working(message, t("fb_token_title"), t("fb_step_token"), reply=True) as view:
            try:
                status = await fallback.set_token(actor, raw)
            except InvalidOperation as exc:
                await view.result(*_retry_screen(exc, "admin:ft:more" if setup else "admin:ft:token"))
                return
            notice = t("fb_token_saved", status=h(status))
            try:
                # Checked against the zone right away: a token for another zone would
                # only fail at the switch.
                notice += "\n" + t("fb_token_zone_ok", zone=code(await fallback.check_zone(actor)))
            except InvalidOperation as exc:
                notice += "\n" + h(service_error_text(exc))
            await state.clear()
            screen = await _setup_screen(services, actor, state, notice) if setup else await more_screen(services, actor, notice)
        await view.result(*(screen or (notice, back_keyboard())))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(AdminFallbackStates.name)
async def fallback_name_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        actor = await _typed(message, state, services)
        if actor is None:
            return
        try:
            await _service(services).add_name(actor, message.text or "")
        except InvalidOperation as exc:
            await _retry(message, exc, "admin:ft:names")
            return
        await state.clear()
        text, markup = await _names_screen(services, actor, t("fb_name_added"))
        await message.answer(text, reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(AdminFallbackStates.main_ipv4)
@router.message(AdminFallbackStates.spare_ipv4)
async def fallback_address_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        actor = await _typed(message, state, services)
        if actor is None:
            return
        which = "main" if await state.get_state() == AdminFallbackStates.main_ipv4.state else "spare"
        try:
            await _service(services).set_address(actor, which, message.text or "")
        except InvalidOperation as exc:
            await _retry(message, exc)
            return
        await _done(message, state, services, actor, t("relay_saved"))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(AdminFallbackStates.origin)
async def fallback_origin_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        actor = await _typed(message, state, services)
        if actor is None:
            return
        await state.clear()
        async with working(message, t("fb_origin_title"), _origin_steps(), reply=True) as view:
            notice, ok = await _set_origin(services, actor, message.text or "", view)
            screen = await _after_origin(services, actor, state, notice, ok)
        await view.result(*screen)
    except Exception as exc:
        await answer_message_error(message, exc)
