"""«🛟 Следить за main» on the page of a relay abroad (services/main_watch.py, docs/rescue-bot.md).

* ``rwatch:<relay>`` — what it is and how it does;
* ``rwatch:on:<relay>`` / ``rwatch:off:<relay>`` — the switch (TOTP ``relay_watch``: the rescue
  bot's token goes to another server).

SUPERADMIN only, every handler checks it.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import working
from bot.totp_gate import require_totp
from i18n import t
from services.errors import InvalidOperation, ServiceError
from services.main_watch import MainWatchService, WatchView
from utils.formatting import h

router = Router()


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def watch_screen(view: WatchView, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    relay = view.relay
    lines = [t("main_watch_title", name=h(relay.name)), "", t("main_watch_about"), "", t(f"main_watch_state_{view.state}", name=h(relay.name))]
    if notice:
        lines += ["", notice]
    rows: list[list[InlineKeyboardButton]] = []
    if view.state == "old_agent":
        rows.append(_row(t("btn_relay_agent_update"), f"admin:relay:{relay.id}:ag:up"))
    elif view.state in ("no_rescue", "token"):
        rows.append(_row(t("btn_rescue"), "rsc:menu"))
    if view.on:
        rows.append(_row(t("btn_main_watch_off"), f"rwatch:off:{relay.id}"))
    elif view.state == "off":
        rows.append(_row(t("btn_main_watch_on"), f"rwatch:on:{relay.id}"))
    rows.append(_row(t("btn_relay_page"), f"admin:relay:{relay.id}"))
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def _service(services: Services) -> MainWatchService:
    if services.main_watch is None:
        raise InvalidOperation("no watch service", key="rescue_err_missing")
    return services.main_watch


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


def _relay_id(callback: CallbackQuery) -> int:
    return int(str(callback.data).rsplit(":", 1)[1])


@router.callback_query(F.data.regexp(r"^rwatch:\d+$"))
async def relay_watch(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        text, markup = watch_screen(await _service(services).view(callback.from_user.id, _relay_id(callback)))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^rwatch:(on|off):\d+$"))
async def relay_watch_switch(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_watch"):
            return
        service, actor, relay_id = _service(services), callback.from_user.id, _relay_id(callback)
        on = str(callback.data).startswith("rwatch:on:")
        await safe_callback_answer(callback)
        name = h((await service.view(actor, relay_id)).relay.name)
        async with working(callback.message, t("main_watch_title", name=name), t("main_watch_working")):
            try:
                if on:
                    view, notice = await service.enable(actor, relay_id), t("main_watch_on_done")
                else:
                    view, notice = await service.disable(actor, relay_id), t("main_watch_off_done")
            except ServiceError as exc:
                view, notice = await service.view(actor, relay_id), h(service_error_text(exc))
                if not on:
                    notice = t("main_watch_off_failed", error=notice)
        text, markup = watch_screen(view, notice)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)
