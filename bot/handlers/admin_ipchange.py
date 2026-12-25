"""«🌐 Смена IP» — the wizard's screen of the main server's address (docs/ip-change.md).

SUPERADMIN only. The screen reads the address the bot expects (``schema_meta``), what the
host has now (the WAN interface, the egress) and whether the links carry an address or a
name (services/ip_change.py). Every change of the host is a run of the wizard's
``ipchange`` mode — a plan with the diff, then «✅ Применить», both behind TOTP:

  «▶️ Составить план: A → B»     the drift the detector saw (also the alert's button)
  «✏️ Другой новый адрес»         TOTP, then the address typed
  «✅ Это ожидаемый адрес»        the move was intended and nothing needs changing
  «🔗 Ссылки на DNS-имя»          its own confirmed step: direct links on a name the bot
                                  rewrites; the owners of standalone keys are told at once
  «📣 Разослать «обновите ключ»»  after a run: the keys whose links still carry the old
                                  address
"""

from __future__ import annotations

import asyncio
import logging
from typing import cast

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.fsm.states import IpChangeStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.ipchange_views import (
    cancel_keyboard,
    links_back_keyboard,
    links_back_text,
    links_confirm_keyboard,
    links_confirm_text,
    links_keyboard,
    links_text,
    name_tag,
    new_ip_prompt,
    notify_confirm_keyboard,
    notify_confirm_text,
    screen_keyboard,
    screen_text,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.totp_gate import require_totp, still_elevated
from bot.wizard_views import mode_title, run_view
from i18n import t
from services.errors import InvalidOperation, ServiceError
from services.ip_change import IpChangeService, LinksCandidate, LinksOverview, NoticeResult
from services.notices import with_ok
from services.wizard import WizardService
from services.wizard_modes import ipv4_ok
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)
# The notices being sent (a reference keeps the task alive until it is done).
_SENDING: set[asyncio.Task[None]] = set()


def _service(services: Services) -> IpChangeService:
    service = getattr(services, "ip_change", None)
    if service is None:
        raise ServiceError("смена IP не подключена", key="ipc_unavailable")
    return cast(IpChangeService, service)


def _wizard(services: Services) -> WizardService:
    if services.wizard is None:
        raise ServiceError("мастер не подключён", key="wizard_unavailable")
    return services.wizard


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def ipchange_view(services: Services, actor: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    overview = await _service(services).overview(actor)
    return screen_text(overview, notice), screen_keyboard(overview)


async def _already_running(callback: CallbackQuery, wizard: WizardService) -> bool:
    active = await wizard.active()
    if active is None:
        return False
    await safe_callback_answer(
        callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True
    )
    return True


@router.callback_query(F.data == "ipc:menu")
async def ipchange_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await state.clear()
        text, markup = await ipchange_view(services, callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _start(message: Message, actor: int, services: Services, new: str) -> None:
    """The run's plan on *message* (the caller checked TOTP and that nothing runs)."""
    wizard = _wizard(services)
    async with wizard.exclusive():
        busy = await wizard.active()
        if busy is not None:
            await safe_edit_message_text(message, t("wizard_already_running", id=busy.id, mode=h(mode_title(busy.mode))),
                                         reply_markup=cancel_keyboard())
            return
        run = await _service(services).start(actor, new, chat_id=message.chat.id, message_id=message.message_id)
        text, markup = run_view(run, await wizard.snapshot(run.id))
        await safe_edit_message_text(message, text, reply_markup=markup)


@router.callback_query(F.data.regexp(r"^ipc:plan:[0-9.]{7,15}$"))
async def ipchange_plan(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«▶️ Составить план» (the screen or the drift alert): a run to the address it names."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None and callback.data is not None
        new = callback.data.rsplit(":", 1)[-1]
        if not ipv4_ok(new):
            await safe_callback_answer(callback, t("ipc_err_bad_ipv4", value=new), show_alert=True)
            return
        if await _already_running(callback, _wizard(services)):
            return
        if not await require_totp(callback, state, services, action="wizard_ipchange"):
            return
        await safe_callback_answer(callback)
        await _start(cast(Message, callback.message), callback.from_user.id, services, new)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "ipc:new")
async def ipchange_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✏️ Другой новый адрес»: TOTP, then the address typed."""
    try:
        if not await _guard(callback, services):
            return
        if await _already_running(callback, _wizard(services)):
            return
        if not await require_totp(callback, state, services, action="wizard_ipchange"):
            return
        await state.set_state(IpChangeStates.new_ip)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, new_ip_prompt(), reply_markup=cancel_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(IpChangeStates.new_ip)
async def ipchange_new_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if message.from_user is None:
            return
        if not await ensure_private_message(message, t("admin_private_only_text")):
            return
        await require_superadmin(services, message.from_user.id)
        if not await still_elevated(services, message.from_user.id):
            await state.clear()
            await message.answer(t("relay_reauth"), reply_markup=cancel_keyboard())
            return
        value = (message.text or "").strip()
        if not ipv4_ok(value):
            await message.answer(t("ipc_err_bad_ipv4", value=h(value[:40])), reply_markup=cancel_keyboard())
            return
        await state.clear()
        holder = await message.answer(t("ipc_starting", new=code(value)))
        try:
            await _start(holder, message.from_user.id, services, value)
        except InvalidOperation as exc:
            await safe_edit_message_text(holder, h(service_error_text(exc)), reply_markup=cancel_keyboard())
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(r"^ipc:accept:[0-9.]{7,15}$"))
async def ipchange_accept(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Это ожидаемый адрес»: the detector stops reporting this move."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        if not await require_totp(callback, state, services, action="wizard_ipchange"):
            return
        address = callback.data.rsplit(":", 1)[-1]
        await _service(services).accept_observed(callback.from_user.id, address)
        text, markup = await ipchange_view(services, callback.from_user.id, t("ipc_accepted", address=code(address)))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🔗 Ссылки на DNS-имя» ─────────────────────────────────────────────────────


async def links_view(services: Services, actor: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    overview = await _service(services).links_overview(actor)
    text = links_text(overview)
    return (f"{notice}\n\n{text}" if notice else text), links_keyboard(overview)


@router.callback_query(F.data == "ipc:links")
async def ipchange_links(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await state.clear()
        text, markup = await links_view(services, callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _candidate(services: Services, actor: int, tag: str) -> tuple[LinksOverview, LinksCandidate | None]:
    overview = await _service(services).links_overview(actor)
    found = next((c for c in overview.candidates if name_tag(c.name) == tag and c.ok), None)
    return overview, found


@router.callback_query(F.data.regexp(r"^ipc:lk:[0-9a-f]{10}$"))
async def ipchange_links_pick(callback: CallbackQuery, services: Services) -> None:
    """A name chosen: what the switch does, and «✅ Перевести ссылки»."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None
        overview, candidate = await _candidate(services, callback.from_user.id, callback.data.rsplit(":", 1)[-1])
        if candidate is None:
            await safe_callback_answer(callback, t("ipc_links_gone"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, links_confirm_text(overview, candidate),
                                     reply_markup=links_confirm_keyboard(candidate))
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _send_in_background(bot: Bot, chat_id: int, service: IpChangeService, actor: int, spec: dict[str, object] | None) -> None:
    async def run() -> None:
        try:
            result: NoticeResult = await service.send_notice(actor, spec)
            await bot.send_message(chat_id, t("ipc_notice_sent", owners=result.owners, keys=result.keys, sent=result.sent,
                                              failed=result.failed), reply_markup=with_ok())
        except Exception as exc:
            logger.warning("IP notice failed (%s: %s)", type(exc).__name__, exc)
            try:
                # A refusal in its own words; never raised out of the task (the admin may be
                # unreachable too).
                await bot.send_message(chat_id, t("ipc_notice_failed", error=h(service_error_text(exc))), reply_markup=with_ok())
            except Exception as again:
                logger.warning("IP notice failure not reported (%s)", type(again).__name__)

    task = asyncio.create_task(run())
    _SENDING.add(task)
    task.add_done_callback(_SENDING.discard)


@router.callback_query(F.data.regexp(r"^ipc:lkgo:[0-9a-f]{10}$"))
async def ipchange_links_go(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    """The switch (TOTP): direct links on the name, then «обновите ключ» to the owners of
    standalone direct keys — at once, in the background."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None and callback.message is not None
        if not await require_totp(callback, state, services, action="links_to_name"):
            return
        actor = callback.from_user.id
        _overview, candidate = await _candidate(services, actor, callback.data.rsplit(":", 1)[-1])
        if candidate is None:
            await safe_callback_answer(callback, t("ipc_links_gone"), show_alert=True)
            return
        service = _service(services)
        try:
            spec = await service.links_switch(actor, candidate.name)
        except InvalidOperation as exc:
            await safe_callback_answer(callback, service_error_text(exc), show_alert=True)
            return
        count = len(spec.get("key_ids") or [])
        if count:
            _send_in_background(bot, callback.message.chat.id, service, actor, spec)
        text, markup = await links_view(services, actor, t("ipc_links_switched", host=code(candidate.name), keys=count))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "ipc:lkback")
async def ipchange_links_back(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        overview = await _service(services).links_overview(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, links_back_text(overview), reply_markup=links_back_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "ipc:lkbackgo")
async def ipchange_links_back_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        if not await require_totp(callback, state, services, action="links_to_name"):
            return
        await _service(services).links_revert(callback.from_user.id)
        text, markup = await links_view(services, callback.from_user.id, t("ipc_links_reverted"))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «📣 Разослать «обновите ключ»» ────────────────────────────────────────────


@router.callback_query(F.data == "ipc:notify")
async def ipchange_notify(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        overview = await _service(services).overview(callback.from_user.id)
        if not overview.notice_owners:
            await safe_callback_answer(callback, t("ipc_notice_none"), show_alert=True)
            return
        spec = await _service(services).pending_notice(callback.from_user.id) or {}
        keys = len(await _service(services).notice_keys(spec))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, notify_confirm_text(overview.notice_owners, keys),
                                     reply_markup=notify_confirm_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "ipc:notify:go")
async def ipchange_notify_go(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        if not await require_totp(callback, state, services, action="ipc_notice"):
            return
        service = _service(services)
        if await service.pending_notice(callback.from_user.id) is None:
            await safe_callback_answer(callback, t("ipc_notice_none"), show_alert=True)
            return
        _send_in_background(bot, callback.message.chat.id, service, callback.from_user.id, None)
        text, markup = await ipchange_view(services, callback.from_user.id, t("ipc_notice_sending"))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "ipc:notify:drop")
async def ipchange_notify_drop(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await _service(services).drop_notice(callback.from_user.id)
        text, markup = await ipchange_view(services, callback.from_user.id, t("ipc_notice_dropped"))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)
