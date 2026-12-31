"""«📱 Устройства» (docs/devices.md#the-screens): the presses. The buttons and the texts are bot/device_views.py.

A person sees their own devices and unbinds one in 24 hours. A superadmin sees anybody's from the card of the
person, unbinds any and sets the limit. services/devices.py checks the right once more and writes the audit; the
second factor is not asked for: whatever is done here is undone here (bot/totp_policy.py).
"""

from __future__ import annotations

from dataclasses import dataclass

from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot import device_views as views
from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import InvalidCallbackData, answer_callback_error
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from i18n import t
from models.dto import User
from models.enums import UserRole
from services.devices import DeviceService
from services.errors import InvalidOperation
from services.user_texts import paragraphs

router = Router()


@dataclass(frozen=True, slots=True)
class _Press:
    """*owner*: whose devices it is about. *value*: what stands in the button."""

    actor: User
    owner: User
    origin: views.Origin
    value: str
    service: DeviceService

    @property
    def one_a_day(self) -> bool:
        return self.actor.role is not UserRole.SUPERADMIN


async def _pressed(callback: CallbackQuery, services: Services, *, admin: bool = False) -> _Press | None:
    """Who pressed what; None: not in a private chat. *admin*: a button of an admin's card alone."""
    if not await ensure_private_callback(callback):
        return None
    await safe_callback_answer(callback)
    parsed = views.parse_data(callback.data)
    if parsed is None or (admin and parsed[0].card != views.PERSON):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    if services.devices is None:
        raise InvalidOperation("the devices are not wired", key="action_stale")
    origin, value = parsed
    if origin.card == views.PERSON:
        actor = await require_superadmin(services, callback.from_user.id)
        owner = await services.users.get_user(origin.id)
    else:
        actor = owner = await services.users.require_approved_or_admin(callback.from_user.id)
    return _Press(actor, owner, origin, value, services.devices)


async def _show_list(callback: CallbackQuery, press: _Press, *, page: int = 0, said: str = "") -> None:
    found = await press.service.of_person(press.owner.telegram_user_id)
    text, markup = views.list_screen(found, press.origin, press.owner, one_a_day=press.one_a_day, page=page)
    await safe_edit_message_text(callback.message, paragraphs(said, text), reply_markup=markup)


@router.callback_query(F.data.startswith("dev:l:"))
async def devices_list(callback: CallbackQuery, services: Services) -> None:
    """The devices, the last to come first; the value is the page."""
    try:
        press = await _pressed(callback, services)
        if press is None:
            return
        await _show_list(callback, press, page=int(press.value) if press.value.isdecimal() else 0)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("dev:a:"))
async def device_unbind_ask(callback: CallbackQuery, services: Services) -> None:
    """«Отвязать …?»"""
    try:
        press = await _pressed(callback, services)
        if press is None:
            return
        found = await press.service.of_person(press.owner.telegram_user_id)
        device = next((device for device in found.devices if device.short_id == press.value), None)
        if device is None:
            await _show_list(callback, press, said=t("dev_gone"))
            return
        text, markup = views.ask_screen(device, press.origin, one_a_day=press.one_a_day)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("dev:u:"))
async def device_unbind(callback: CallbackQuery, services: Services) -> None:
    """The place of a device is free again."""
    try:
        press = await _pressed(callback, services)
        if press is None:
            return
        device = await press.service.unbind(press.actor.telegram_user_id, press.owner.telegram_user_id, press.value)
        await _show_list(callback, press, said=t("dev_unbound" if device is not None else "dev_gone"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("dev:m:"))
async def device_limit_menu(callback: CallbackQuery, services: Services) -> None:
    """The limit of the person."""
    try:
        press = await _pressed(callback, services, admin=True)
        if press is None:
            return
        found = await press.service.of_person(press.owner.telegram_user_id)
        text, markup = views.limit_screen(found, press.origin, press.owner, common=services.settings.device_limit_default)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("dev:s:"))
async def device_limit(callback: CallbackQuery, services: Services) -> None:
    """A limit of their own, or the common one again."""
    try:
        press = await _pressed(callback, services, admin=True)
        if press is None:
            return
        if press.value != views.COMMON and not press.value.isdecimal():
            raise InvalidCallbackData(t("invalid_callback_btn"))
        limit = None if press.value == views.COMMON else int(press.value)
        await press.service.set_limit(press.actor.telegram_user_id, press.owner.telegram_user_id, limit)
        await _show_list(callback, press, said=views.limit_said(limit, services.settings.device_limit_default))
    except Exception as exc:
        await answer_callback_error(callback, exc)
