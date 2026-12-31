"""«⚙️ Параметры» — the settings of .env the owner changes from the bot (docs/parameters.md).

SUPERADMIN only. What is offered is config/settings_catalog.py: no secret, path, unit name, host
or port. A pick goes into the admin's DRAFT; one «✅ Применить» under «было → стало» starts one run
of the wizard's ``settings`` mode, so the bot restarts once however many values changed:

  prm:menu, prm:g:<group>, prm:p:<NAME>   the groups, a group's values, a parameter's card
  prm:v:<NAME>:<value>, prm:in:<NAME>     a value picked / typed → the draft
  prm:rst:<NAME>, prm:rstg:<group>        back to the factory value (the line goes) → the draft
  prm:draft, prm:drop                     «было → стало», and the draft dropped
  prm:go:<tag>                            the run (TOTP); <tag> is the screen it stands under
  prm:hist[:<page>], prm:undo:<run>       the last changes; one of them back → the draft
  prm:on:<protocol>                       a protocol's *_ENABLED switched on («🧩 Протоколы»; TOTP)
"""

from __future__ import annotations

from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.device_views import common_limit_text
from bot.fsm.states import ParamStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.param_input import parse_value
from bot.param_views import (
    ask_keyboard,
    ask_text,
    card_keyboard,
    card_text,
    draft_keyboard,
    draft_text,
    group_keyboard,
    group_text,
    history_screen,
    menu_keyboard,
    menu_text,
    undo_notice,
)
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.totp_gate import require_totp
from bot.wizard_views import mode_title, run_view
from config.settings_catalog import DAYS, GROUPS, INT, PARAMETERS, TEXT, Parameter
from i18n import t
from services.errors import InvalidOperation, ServiceError
from services.settings_params import ParamsView, SettingsParamsService
from services.wizard import WizardService
from utils.formatting import h

router = Router()


def _service(services: Services) -> SettingsParamsService:
    if services.settings_params is None:
        raise ServiceError("параметры не подключены", key="wizard_unavailable")
    return services.settings_params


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


def _parameter(name: str) -> Parameter:
    param = PARAMETERS.get(name)
    if param is None:
        raise ServiceError("нет такого параметра", key="param_err_value")
    return param


async def _card(services: Services, view: ParamsView, param: Parameter) -> tuple[str, InlineKeyboardMarkup]:
    state = view.states[param.name]
    facts = ""
    if param.name == "DEVICE_LIMIT_DEFAULT" and services.devices is not None:
        try:
            facts = common_limit_text(await services.devices.common_limit_facts())
        except ServiceError as exc:
            facts = f"⚠️ {h(service_error_text(exc))}"
    return card_text(state, facts), card_keyboard(view, state)


@router.callback_query(F.data == "prm:menu")
async def params_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        view = await _service(services).view(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, menu_text(view), reply_markup=menu_keyboard(view))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:g:[a-z]{1,20}$"))
async def params_group(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        group = callback.data.rsplit(":", 1)[-1]
        if group not in GROUPS:
            raise ServiceError("нет такой группы", key="param_err_value")
        await state.clear()
        view = await _service(services).view(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, group_text(view, group), reply_markup=group_keyboard(view, group))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:p:[A-Z0-9_]{1,48}$"))
async def params_card(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        param = _parameter(callback.data.rsplit(":", 1)[-1])
        await state.clear()
        text, markup = await _card(services, await _service(services).view(callback.from_user.id), param)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:v:[A-Z0-9_]{1,48}:[^:]{0,24}$"))
async def params_pick(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A ready value of the card: into the draft."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        name, value = callback.data.split(":", 3)[2:]
        param = _parameter(name)
        await state.clear()
        text, markup = await _card(services, await _service(services).pick(callback.from_user.id, name, value), param)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:rst:[A-Z0-9_]{1,48}$"))
async def params_reset(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«↩️ Сбросить к заводскому»: the line goes from .env — into the draft."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        param = _parameter(callback.data.rsplit(":", 1)[-1])
        await state.clear()
        text, markup = await _card(services, await _service(services).pick(callback.from_user.id, param.name, None), param)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:rstg:[a-z]{1,20}$"))
async def params_reset_group(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        group = callback.data.rsplit(":", 1)[-1]
        view = await _service(services).reset_group(callback.from_user.id, group)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, group_text(view, group), reply_markup=group_keyboard(view, group))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:in:[A-Z0-9_]{1,48}$"))
async def params_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✏️ Ввести значение»."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        param = _parameter(callback.data.rsplit(":", 1)[-1])
        if param.kind not in (INT, DAYS, TEXT):
            raise ServiceError("значение выбирают кнопкой", key="param_err_value")
        await state.set_state(ParamStates.value)
        await state.update_data(param=param.name)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, ask_text(param), reply_markup=ask_keyboard(param))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(ParamStates.value)
async def params_typed(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if message.from_user is None:
            return
        if not await ensure_private_message(message, t("admin_private_only_text")):
            return
        await require_superadmin(services, message.from_user.id)
        param = _parameter(str((await state.get_data()).get("param")))
        value = parse_value(param, (message.text or "")[:100])
        if value is None:
            await message.answer(f"{t('param_err_typed')}\n\n{ask_text(param)}", reply_markup=ask_keyboard(param))
            return
        view = await _service(services).pick(message.from_user.id, param.name, value)
        await state.clear()
        text, markup = await _card(services, view, param)
        await message.answer(text, reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "prm:draft")
async def params_draft(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«было → стало» of everything picked."""
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        view = await _service(services).view(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, draft_text(view), reply_markup=draft_keyboard(view))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "prm:drop")
async def params_drop(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await _service(services).drop(callback.from_user.id)
        view = await _service(services).view(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, menu_text(view, t("param_dropped")), reply_markup=menu_keyboard(view))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _already_running(callback: CallbackQuery, wizard: WizardService) -> bool:
    active = await wizard.active()
    if active is None:
        return False
    await safe_callback_answer(callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True)
    return True


@router.callback_query(F.data.regexp(r"^prm:go:[0-9a-f]{16}$"))
async def params_apply(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Применить»: one run for the whole draft (TOTP)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.message is not None
        wizard = _wizard(services)
        if await _already_running(callback, wizard):
            return
        if not await require_totp(callback, state, services, action="wizard_settings"):
            return
        actor, message = callback.from_user.id, cast(Message, callback.message)
        async with wizard.exclusive():
            try:
                run = await _service(services).apply(actor, callback.data.rsplit(":", 1)[-1],
                                                     chat_id=message.chat.id, message_id=message.message_id)
            except InvalidOperation as exc:
                view = await _service(services).view(actor)
                await safe_callback_answer(callback)
                await safe_edit_message_text(message, draft_text(view, h(service_error_text(exc))), reply_markup=draft_keyboard(view))
                return
            text, markup = run_view(run, await wizard.snapshot(run.id))
            await safe_callback_answer(callback)
            await safe_edit_message_text(message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:hist(:[0-9]{1,2})?$"))
async def params_history(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        page = callback.data.removeprefix("prm:hist").removeprefix(":")
        text, markup = history_screen(await _service(services).view(callback.from_user.id), int(page or 0))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:undo:[0-9]{1,10}$"))
async def params_undo(callback: CallbackQuery, services: Services) -> None:
    """«↩️ Вернуть»: what that change replaced, as a draft to look at and apply."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        view, left = await _service(services).undo(callback.from_user.id, int(callback.data.rsplit(":", 1)[-1]))
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, draft_text(view, undo_notice(left)), reply_markup=draft_keyboard(view))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^prm:on:[a-z0-9]{1,20}$"))
async def params_protocol_on(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Включить» of a protocol that .env switches off (bot/handlers/admin_modules.py): its
    ``*_ENABLED`` through the same mode. One that is not on the host is installed, not switched on."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.message is not None
        protocol = callback.data.rsplit(":", 1)[-1]
        install = services.protocol_install
        if install is not None and (install.host_state(protocol) == "uninstalled" or install.installable(protocol)):
            await safe_callback_answer(callback, t("param_not_installed_alert"), show_alert=True)
            return
        wizard = _wizard(services)
        if await _already_running(callback, wizard):
            return
        if not await require_totp(callback, state, services, action="wizard_settings"):
            return
        message = cast(Message, callback.message)
        async with wizard.exclusive():
            run = await _service(services).switch_on(callback.from_user.id, protocol, chat_id=message.chat.id, message_id=message.message_id)
            text, markup = run_view(run, await wizard.snapshot(run.id))
            await safe_callback_answer(callback)
            await safe_edit_message_text(message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)
