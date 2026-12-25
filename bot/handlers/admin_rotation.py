"""«🔑 Ротация REALITY», «🚨 Компрометация», «⬆️ Xray / Hysteria2» — the wizard's screens of the
secrets and the cores (docs/reality-rotation.md, docs/compromise.md, docs/core-update.md).

SUPERADMIN only. Every change is a run of a wizard mode — a plan with the diff, then «✅ Применить»
(bot/handlers/admin_wizard.py), both behind TOTP (the modes are dangerous):

  rea:go:both|sid|key   a REALITY rotation (`reality`, stage=rotate); the shortId with a grace
  rea:finish            the end of the grace (`stage=finish`: the old shortId goes)
  rea:notify(:go)       «обновите ключ» to the owners of links imported by hand
  cmp:m:<mask>          the checkboxes (the mask travels in the callback data: no state here)
  cmp:go:<mask>         the run of `compromise` with the ticked categories
  cmp:notify(:go)       the ONE broadcast after it
  core:menu             the cores, the settings (how many binaries are kept, the new-version notice)
  core:c:<component>    one core: installed, the latest stable and prerelease, the kept binaries
  core:l:<component>:<n>  its releases, a page at a time
  core:v:<component>:<tag>  the update to that version (`core`, version=<tag>): a downgrade, a
                        prerelease or a kept binary (no download) all go through the helper's plan
  core:go:<component>   the latest stable release (`core`), or Xray's geodata (component geodata)
  core:keep / core:notify  the settings (SUPERADMIN, audited)
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any, cast

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import reading
from bot.rotation_views import (
    categories_of_mask,
    compromise_keyboard,
    compromise_notify_text,
    compromise_text,
    core_component_keyboard,
    core_component_text,
    core_keyboard,
    core_text,
    core_versions_keyboard,
    core_versions_text,
    notify_confirm_keyboard,
    reality_keyboard,
    reality_notify_text,
    reality_text,
)
from bot.totp_gate import require_totp
from bot.wizard_views import mode_title, run_view
from i18n import t
from models.dto import WizardRun
from services.compromise import CATEGORIES, CompromiseService
from services.core_update import KEEP_CHOICES, CoreUpdateService
from services.errors import ServiceError
from services.reality_rotation import RealityRotationService
from services.wizard import WizardService
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)
_SENDING: set[asyncio.Task[None]] = set()
_MAX_MASK = (1 << len(CATEGORIES)) - 1


def _wizard(services: Services) -> WizardService:
    if services.wizard is None:
        raise ServiceError("мастер не подключён", key="wizard_unavailable")
    return services.wizard


def _reality(services: Services) -> RealityRotationService:
    service = getattr(services, "reality", None)
    if service is None:
        raise ServiceError("ротация REALITY не подключена", key="rea_unavailable")
    return cast(RealityRotationService, service)


def _compromise(services: Services) -> CompromiseService:
    service = getattr(services, "compromise", None)
    if service is None:
        raise ServiceError("компрометация не подключена", key="cmp_unavailable")
    return cast(CompromiseService, service)


def _core(services: Services) -> CoreUpdateService:
    service = getattr(services, "core_update", None)
    if service is None:
        raise ServiceError("обновление ядер не подключено", key="core_unavailable")
    return cast(CoreUpdateService, service)


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _already_running(callback: CallbackQuery, wizard: WizardService) -> bool:
    active = await wizard.active()
    if active is None:
        return False
    await safe_callback_answer(
        callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True
    )
    return True


async def _show_run(message: Message, wizard: WizardService, run: WizardRun) -> None:
    text, markup = run_view(run, await wizard.snapshot(run.id))
    await safe_edit_message_text(message, text, reply_markup=markup)


async def _report_failure(bot: Bot, chat_id: int, exc: Exception) -> None:
    """The broadcast's failure to the admin — a refusal in its own words; never raised out of
    the background task (the admin may be unreachable too)."""
    try:
        await bot.send_message(chat_id, t("ipc_notice_failed", error=h(service_error_text(exc))))
    except Exception as again:
        logger.warning("Rotation notice failure not reported (%s)", type(again).__name__)


def _in_background(bot: Bot, chat_id: int, *, job: Coroutine[Any, Any, str]) -> None:
    """The broadcast runs after the button answered (a few hundred users take a while); its
    summary comes as a message of its own."""

    async def run() -> None:
        try:
            await bot.send_message(chat_id, await job)
        except Exception as exc:
            logger.warning("Rotation notice failed (%s: %s)", type(exc).__name__, exc)
            await _report_failure(bot, chat_id, exc)

    task = asyncio.create_task(run())
    _SENDING.add(task)
    task.add_done_callback(_SENDING.discard)


# ── «🔑 Ротация REALITY» ──────────────────────────────────────────────────────


async def reality_view(services: Services, actor: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    overview = await _reality(services).overview(actor)
    return reality_text(overview, notice), reality_keyboard(overview)


@router.callback_query(F.data == "rea:menu")
async def reality_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await state.clear()
        text, markup = await reality_view(services, callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rea:go:(both|sid|key)$"))
async def reality_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A rotation: TOTP, then the run's plan on this message (what breaks, said plainly)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        wizard = _wizard(services)
        if await _already_running(callback, wizard):
            return
        if not await require_totp(callback, state, services, action="wizard_reality"):
            return
        kind = callback.data.rsplit(":", 1)[-1]
        async with wizard.exclusive():
            run = await _reality(services).start(
                callback.from_user.id, key=kind in ("both", "key"), sid=kind in ("both", "sid"), grace=True,
                chat_id=callback.message.chat.id, message_id=callback.message.message_id,
            )
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            await _show_run(cast(Message, callback.message), wizard, run)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rea:finish")
async def reality_finish(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The end of the grace: the old shortId leaves shortIds."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        wizard = _wizard(services)
        if await _already_running(callback, wizard):
            return
        if not await require_totp(callback, state, services, action="wizard_reality"):
            return
        async with wizard.exclusive():
            run = await _reality(services).finish(callback.from_user.id, chat_id=callback.message.chat.id,
                                                  message_id=callback.message.message_id)
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            await _show_run(cast(Message, callback.message), wizard, run)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rea:notify")
async def reality_notify(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        overview = await _reality(services).overview(callback.from_user.id)
        if not overview.notice_keys:
            await safe_callback_answer(callback, t("ipc_notice_none"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, reality_notify_text(overview),
                                     reply_markup=notify_confirm_keyboard("rea:notify:go", "rea:menu"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rea:notify:go")
async def reality_notify_go(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        if not await require_totp(callback, state, services, action="reality_notice"):
            return
        service = _reality(services)
        if await service.pending_notice(callback.from_user.id) is None:
            await safe_callback_answer(callback, t("ipc_notice_none"), show_alert=True)
            return
        actor = callback.from_user.id

        async def job() -> str:
            result = await service.send_notice(actor)
            return t("ipc_notice_sent", owners=result.owners, keys=result.keys, sent=result.sent, failed=result.failed)

        _in_background(bot, callback.message.chat.id, job=job())
        text, markup = await reality_view(services, actor, t("ipc_notice_sending"))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🚨 Компрометация» ────────────────────────────────────────────────────────


def _mask(data: str) -> int:
    tail = data.rsplit(":", 1)[-1]
    if not tail.isdigit() or not 0 <= int(tail) <= _MAX_MASK:
        raise ServiceError("плохая отметка", key="cmp_err_nothing")
    return int(tail)


async def compromise_view(services: Services, actor: int, mask: int, notice: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    service = _compromise(services)
    preview = await service.preview(actor, categories_of_mask(mask))
    pending = await service.pending_notice(actor)
    users = len((pending or {}).get("users") or {})
    return compromise_text(preview, users, notice), compromise_keyboard(mask, users)


@router.callback_query(F.data == "cmp:menu")
@router.callback_query(F.data.regexp(r"^cmp:m:\d{1,2}$"))
async def compromise_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The checkboxes and «затронет N пользователей» for what is ticked."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        await state.clear()
        mask = 0 if callback.data == "cmp:menu" else _mask(callback.data)
        text, markup = await compromise_view(services, callback.from_user.id, mask)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^cmp:go:\d{1,2}$"))
async def compromise_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        wizard = _wizard(services)
        if await _already_running(callback, wizard):
            return
        if not await require_totp(callback, state, services, action="wizard_compromise"):
            return
        async with wizard.exclusive():
            run = await _compromise(services).start(callback.from_user.id, categories_of_mask(_mask(callback.data)),
                                                    chat_id=callback.message.chat.id,
                                                    message_id=callback.message.message_id)
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            await _show_run(cast(Message, callback.message), wizard, run)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "cmp:notify")
async def compromise_notify(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        pending = await _compromise(services).pending_notice(callback.from_user.id)
        if pending is None:
            await safe_callback_answer(callback, t("ipc_notice_none"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, compromise_notify_text(len(pending["users"])),
                                     reply_markup=notify_confirm_keyboard("cmp:notify:go", "cmp:menu"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "cmp:notify:go")
async def compromise_notify_go(callback: CallbackQuery, state: FSMContext, services: Services, bot: Bot) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        if not await require_totp(callback, state, services, action="compromise_notice"):
            return
        service = _compromise(services)
        if await service.pending_notice(callback.from_user.id) is None:
            await safe_callback_answer(callback, t("ipc_notice_none"), show_alert=True)
            return
        actor = callback.from_user.id

        async def job() -> str:
            result = await service.send_notice(actor)
            return t("cmp_notice_sent", users=result.users, sent=result.sent, failed=result.failed)

        _in_background(bot, callback.message.chat.id, job=job())
        text, markup = await compromise_view(services, actor, 0, t("ipc_notice_sending"))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «⬆️ Xray / Hysteria2» ─────────────────────────────────────────────────────


@router.callback_query(F.data == "core:menu")
async def core_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        await state.clear()
        service = _core(services)
        await safe_callback_answer(callback)
        async with reading(callback.message, t("core_title")):
            states = await service.states(callback.from_user.id)
        settings = await service.settings()
        await safe_edit_message_text(callback.message, core_text(states, settings), reply_markup=core_keyboard(states, settings))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^core:c:(xray|hysteria2)$"))
async def core_component(callback: CallbackQuery, services: Services) -> None:
    """One core: installed, the latest stable and prerelease (from the LIST), the kept binaries."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        await safe_callback_answer(callback)
        async with reading(callback.message, t("core_title")):
            overview = await _core(services).overview(callback.from_user.id, callback.data.rsplit(":", 1)[-1])
        await safe_edit_message_text(callback.message, core_component_text(overview),
                                     reply_markup=core_component_keyboard(overview))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^core:l:(xray|hysteria2):([1-9][0-9]?)$"))
async def core_versions(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        _c, _l, component, raw_page = callback.data.split(":")
        service = _core(services)
        await safe_callback_answer(callback)
        async with reading(callback.message, t("core_title")):
            page = await service.release_page(callback.from_user.id, component, int(raw_page))
            installed = next((s.version for s in await service.states(callback.from_user.id) if s.component == component), "")
        await safe_edit_message_text(callback.message, core_versions_text(page, installed),
                                     reply_markup=core_versions_keyboard(page, installed))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _start_core(callback: CallbackQuery, state: FSMContext, services: Services, component: str,
                      version: str) -> None:
    """The plan of `core` (behind TOTP): the helper downloads or takes the kept binary, checks."""
    assert callback.from_user is not None and callback.message is not None
    wizard = _wizard(services)
    if await _already_running(callback, wizard):
        return
    if not await require_totp(callback, state, services, action="wizard_core"):
        return
    async with wizard.exclusive():
        run = await _core(services).start(callback.from_user.id, component, version,
                                          chat_id=callback.message.chat.id, message_id=callback.message.message_id)
        await safe_callback_answer(callback, t("wizard_started", id=run.id))
        await _show_run(cast(Message, callback.message), wizard, run)


@router.callback_query(F.data.regexp(r"^core:go:(xray|hysteria2|geodata)$"))
async def core_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The latest stable release of a core, or Xray's geodata."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await _start_core(callback, state, services, callback.data.rsplit(":", 1)[-1], "")
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^core:v:(xray|hysteria2):((?:app/)?v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})$"))
async def core_version(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Any version (the service checks the tag is this core's; the helper's plan warns on a
    downgrade or a prerelease and refuses one the live config's features are too new for)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _c, _v, component, tag = callback.data.split(":", 3)
        await _start_core(callback, state, services, component, tag)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "core:keep")
async def core_keep(callback: CallbackQuery, services: Services) -> None:
    """How many replaced binaries the next update keeps: the next of KEEP_CHOICES."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        service = _core(services)
        current = (await service.settings()).keep
        nxt = next((k for k in KEEP_CHOICES if k > current), KEEP_CHOICES[0])
        settings = await service.set_keep(callback.from_user.id, nxt)
        states = await service.states(callback.from_user.id)
        await safe_callback_answer(callback, t("core_keep_set", keep=settings.keep))
        await safe_edit_message_text(callback.message, core_text(states, settings), reply_markup=core_keyboard(states, settings))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "core:notify")
async def core_notify(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        service = _core(services)
        settings = await service.set_notify(callback.from_user.id, not (await service.settings()).notify)
        states = await service.states(callback.from_user.id)
        await safe_callback_answer(callback, t("core_notify_set_on") if settings.notify else t("core_notify_set_off"))
        await safe_edit_message_text(callback.message, core_text(states, settings), reply_markup=core_keyboard(states, settings))
    except Exception as exc:
        await answer_callback_error(callback, exc)
