"""«🧩 Мини-апп»: the page of the template editor (``tpl:app*``) and its address (``mapp:*``).

docs/miniapp.md. The page only edits a text: what it sends back goes through the same reader, the
same checks and the same «было → стало» as «📝 Редактировать текстом» (admin_template_text.py), and
nothing is saved before «Сохранить» there. It is opened by a button of the ordinary keyboard — the
only kind Telegram takes ``sendData`` from —, which goes away when the editor answers or is closed.

The address, its check and the wizard of an own domain are services/miniapp.MiniAppService; here are
its screens. The wait has a message of its own, which the background edits: its buttons answer with
new messages.

Superadmin only, private chat only; every handler checks it itself.
"""

from __future__ import annotations

from typing import Any

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InaccessibleMessage, Message

from bot.container import Services
from bot.fsm.states import KeyTemplateStates, MiniAppStates
from bot.handlers.admin_key_templates import callback_ints, enter, enter_message, show_card
from bot.handlers.admin_template_text import DOC, NEW, PENDING, TEMPLATE, pending_template, review_template
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text, show_callback_error
from bot.keyboards import miniapp as kb
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.miniapp import EDITOR_OPEN, dns_text, github_text, leave_text, menu_text, put_away, wizard_screen
from bot.progress import working
from bot.totp_gate import require_totp
from i18n import resolve_locale, t
from services.errors import InvalidOperation, ServiceError
from services.key_templates import FACTORY_MEMBERS, BundleTemplate
from services.key_templates_admin import KeyTemplateService
from services.miniapp import DNS, LEAVE, WAIT, MiniAppError, MiniAppService, MiniAppState
from services.miniapp_state import SEND_MAX_BYTES, page_state, template_of
from services.notices import with_ok
from services.template_text import template_title
from utils.formatting import h

router = Router()


def _service(services: Services) -> MiniAppService:
    if services.miniapp is None:
        raise InvalidOperation("the mini app is not available", key="tpl_unavailable")
    return services.miniapp


def _screen(callback: CallbackQuery) -> Message:
    message = callback.message
    if message is None or isinstance(message, InaccessibleMessage):
        raise InvalidOperation("the message is gone", key="mapp_err_step")
    return message


# ── the editor opens ─────────────────────────────────────────────────────────


async def _open(
    callback: CallbackQuery, state: FSMContext, services: Services, svc: KeyTemplateService, template: BundleTemplate, *,
    version: str | None = None, needs_members: bool = False,
) -> None:
    """The keyboard with the editor's button; *version*: of the stored template *template* is a draft of."""
    message = _screen(callback)
    page = page_state(template, services.relays.snapshot, await svc.placeholders(), flag=svc.flag, language=resolve_locale(),
                      types=svc.types.snapshot, version=version, needs_members=needs_members)
    await safe_callback_answer(callback)
    try:
        url = await _service(services).open_url(callback.from_user.id, page)
        try:
            await message.answer(t("mapp_keyboard"), reply_markup=kb.editor_keyboard(url))
        except TelegramBadRequest:
            raise MiniAppError("Telegram refused the address", key="mapp_err_refused") from None
    except MiniAppError as exc:
        await show_callback_error(callback, exc, kb.refused_keyboard(template.id))
        return
    await state.set_state(KeyTemplateStates.document)
    data: dict[str, Any] = {DOC: _doc(template.id), PENDING: None, EDITOR_OPEN: True}
    await state.update_data(**data)
    await safe_edit_message_text(message, t("mapp_ask", name=h(template_title(template))),
                                 reply_markup=kb.editor_cancel_keyboard(template.id))


def _doc(template_id: int) -> dict[str, Any]:
    """What is edited, for admin_template_text.py. *version*: of a document that says none — another one
    than any stored, so the difference says it may be over somebody's change."""
    return {"what": TEMPLATE if template_id else NEW, "id": template_id, "version": "?" if template_id else "",
            "back": f"tpl:t:{template_id}" if template_id else "tpl:new", "app": True}


@router.callback_query(F.data.regexp(r"^tpl:app:\d{1,9}$"))
async def editor_open(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The editor of a template; ``0`` — a new one, from the factory composition."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:app:", 1)
        if not template_id:
            await _open(callback, state, services, svc, BundleTemplate(
                id=0, name=t("tpl_doc_new_name"), kind="basic", members=FACTORY_MEMBERS["basic"], visibility="admins"))
            return
        row = await svc.template(callback.from_user.id, template_id)
        await _open(callback, state, services, svc, row.template, needs_members=bool(row.subscriptions) or row.template.is_default)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "tpl:appre")
async def editor_again(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Продолжить в редакторе»: with what the difference on the screen shows, not with what is stored."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        pending: Any = (await state.get_data()).get(PENDING)
        if not isinstance(pending, dict) or pending.get("what") not in (TEMPLATE, NEW):
            raise InvalidOperation("nothing to go on with", key="tpl_nothing_pending")
        row = await svc.template(callback.from_user.id, int(pending["id"])) if pending["id"] else None
        old = row.template if row is not None else None
        await _open(callback, state, services, svc, pending_template(pending, old), version=str(pending["expected"]),
                    needs_members=row is not None and (bool(row.subscriptions) or row.template.is_default))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── it answers or is closed ──────────────────────────────────────────────────


@router.message(F.web_app_data)
async def editor_data(message: Message, state: FSMContext, services: Services) -> None:
    """What the editor sent, in any state: the bot may have been restarted meanwhile, the text says
    which template it is. Read and checked like a text of the admin, shown as a difference."""
    try:
        svc = await enter_message(message, state, services)
        if svc is None or message.from_user is None or message.web_app_data is None:
            return
        await put_away(message, state, t("mapp_received"))
        text = message.web_app_data.data
        template_id = template_of(text) if len(text.encode("utf-8", "replace")) <= SEND_MAX_BYTES else None
        if template_id is None:
            raise MiniAppError("not from the editor", key="mapp_err_data")
        doc = _doc(template_id)
        await state.set_state(KeyTemplateStates.document)
        await state.update_data(**{DOC: doc, PENDING: None})
        await review_template(message, state, services, svc, message.from_user.id, text, doc)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(F.text.func(lambda text: text in kb.close_words()))
async def editor_close(message: Message, state: FSMContext, services: Services) -> None:
    """«✖️ Закрыть редактор» of the ordinary keyboard."""
    try:
        svc = await enter_message(message, state, services)
        if svc is None:
            return
        await put_away(message, state, t("mapp_closed"))
        if await state.get_state() == KeyTemplateStates.document.state:
            await state.set_state(None)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(r"^tpl:appx:\d{1,9}$"))
async def editor_cancel(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Отмена» above it: the keyboard goes, the template's card is back."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:appx:", 1)
        await put_away(_screen(callback), state, t("mapp_closed"))
        if await state.get_state() == KeyTemplateStates.document.state:
            await state.set_state(None)
        await safe_callback_answer(callback)
        if template_id:
            await show_card(callback.message, svc, callback.from_user.id, template_id)
        else:
            await safe_edit_message_text(callback.message, t("mapp_closed"), reply_markup=kb.templates_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the address ──────────────────────────────────────────────────────────────


async def _enter_address(callback: CallbackQuery, state: FSMContext, services: Services) -> MiniAppService | None:
    if await enter(callback, services) is None:
        return None
    if await state.get_state() == MiniAppStates.name.state:
        await state.set_state(None)
    return _service(services)


@router.callback_query(F.data.in_({"mapp:menu", "mapp:check"}))
async def address_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Where the page is and whether it opens; ``mapp:check`` looks now."""
    try:
        svc = await _enter_address(callback, state, services)
        if svc is None:
            return
        await safe_callback_answer(callback)
        if callback.data == "mapp:check":
            async with working(callback.message, t("mapp_title"), t("mapp_step_check")):
                now = await svc.recheck(callback.from_user.id)
        else:
            now = await svc.state()
        await safe_edit_message_text(callback.message, menu_text(now), reply_markup=kb.menu_keyboard(now))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _wait(message: Message, svc: MiniAppService, state: MiniAppState) -> None:
    """The message of the wait: the background edits it from now on."""
    text, markup = wizard_screen(state)
    sent = await message.answer(text, reply_markup=markup)
    await svc.shown_at(sent.chat.id, sent.message_id)


@router.callback_query(F.data == "mapp:own")
async def domain_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Подключить свой домен»: asks for the name."""
    try:
        svc = await _enter_address(callback, state, services)
        if svc is None:
            return
        now = await svc.state()
        if now.host or now.wizard is not None:
            raise MiniAppError("there is one", key="mapp_err_busy")
        await state.set_state(MiniAppStates.name)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("mapp_ask_name"), reply_markup=kb.name_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(MiniAppStates.name)
async def domain_name(message: Message, state: FSMContext, services: Services) -> None:
    """The name: checked; then the owner's step at GitHub. Nothing is written anywhere yet."""
    try:
        if await enter_message(message, state, services) is None or message.from_user is None:
            return
        svc = _service(services)
        async with working(message, t("mapp_title"), t("mapp_step_name"), reply=True) as view:
            try:
                checked = await svc.check_name(message.from_user.id, message.text or "")
                await svc.begin(message.from_user.id, checked.name)
            except ServiceError as exc:
                await view.result(h(service_error_text(exc)), kb.name_keyboard())
                return
        await state.set_state(None)
        await view.result(github_text(checked.name, checked.related), kb.github_keyboard())
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.in_({"mapp:gh", "mapp:ghs", "mapp:where"}))
async def domain_github(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Готово» (``ghs`` — although the bot does not see the name at GitHub): the DNS step.
    ``where``: the step the wizard is at."""
    try:
        svc = await _enter_address(callback, state, services)
        if svc is None:
            return
        message, wizard = _screen(callback), (await svc.state()).wizard
        if wizard is None:
            raise MiniAppError("nothing is going on", key="mapp_err_step")
        await safe_callback_answer(callback)
        if callback.data == "mapp:where" and wizard.step != DNS:
            await _wait(message, svc, await svc.state())
            return
        try:
            async with working(message, t("mapp_title"), t("mapp_step_github"), handled=(ServiceError,)):
                step = await svc.github_done(callback.from_user.id, sure=callback.data == "mapp:ghs")
        except ServiceError as exc:
            text, github = h(service_error_text(exc)), exc.key == "mapp_err_github"
            await safe_edit_message_text(
                message, f"{github_text(wizard.name)}\n\n❌ {text}" + (f"\n\n{t('mapp_github_sure')}" if github else ""),
                reply_markup=kb.github_keyboard(sure=github))
            return
        await safe_edit_message_text(message, dns_text(step, wizard.name), reply_markup=kb.dns_keyboard() if step.plan is not None else None)
        if step.plan is None:
            await _wait(message, svc, await svc.state())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "mapp:dns")
async def domain_record(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The CNAME of the plan, behind the code; then the wait."""
    try:
        svc = await _enter_address(callback, state, services)
        if svc is None:
            return
        wizard = (await svc.state()).wizard
        if wizard is None or wizard.step != DNS:
            raise MiniAppError("not this step", key="mapp_err_step")
        if not await require_totp(callback, state, services, action="dns_record", keep_dialog=True):
            return
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, t("mapp_title"), t("fb_step_dns"), handled=(ServiceError,)):
                now = await svc.write_record(callback.from_user.id)
        except ServiceError as exc:
            # The press is answered already: the refusal takes the place of the plan.
            await show_callback_error(callback, exc, kb.dns_keyboard(write=False))
            return
        await safe_edit_message_text(callback.message, t("mapp_record_done", name=h(wizard.name)), reply_markup=with_ok())
        await _wait(_screen(callback), svc, now)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"mapp:look", "mapp:again"}))
async def domain_look(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Under the wait: look now, or wait for another day after one was up."""
    try:
        svc = await _enter_address(callback, state, services)
        if svc is None:
            return
        wizard = (await svc.state()).wizard
        if wizard is None or wizard.step not in (WAIT, LEAVE):
            raise MiniAppError("nothing is waited for", key="mapp_err_step")
        await safe_callback_answer(callback)
        await svc.shown_at(_screen(callback).chat.id, _screen(callback).message_id)
        if callback.data == "mapp:again":
            await svc.repeat(callback.from_user.id)
            await svc.shown_at(_screen(callback).chat.id, _screen(callback).message_id)
        await svc.recheck(callback.from_user.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── cancelled, disconnected ──────────────────────────────────────────────────


@router.callback_query(F.data.in_({"mapp:stop", "mapp:leave"}))
async def domain_leave_plan(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Отменить подключение» ends it at once while nothing was written; after that, and for
    «Отключить», it is a plan: what goes from DNS."""
    try:
        svc = await _enter_address(callback, state, services)
        if svc is None:
            return
        now, message = await svc.state(), _screen(callback)
        if not now.name:
            raise MiniAppError("nothing is going on", key="mapp_err_step")
        await safe_callback_answer(callback)
        if callback.data == "mapp:stop" and await svc.cancel(callback.from_user.id):
            leaving = now.wizard is not None and now.wizard.step == LEAVE
            await safe_edit_message_text(message, t("mapp_stopped" if leaving else "mapp_cancelled"), reply_markup=kb.done_keyboard())
            return
        async with working(message, t("mapp_title"), t("progress_step_read"), reply=True) as view:
            try:
                plan = await svc.leave_plan(callback.from_user.id)
            except ServiceError as exc:
                await view.result("❌ " + h(service_error_text(exc)), kb.back_keyboard())
                return
        await view.result(leave_text(now.name, plan), kb.leave_keyboard(record=plan is not None))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "mapp:leaveok")
async def domain_leave(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The bot's own record goes (behind the code), then the owner's step at GitHub and the free address."""
    try:
        svc = await _enter_address(callback, state, services)
        if svc is None:
            return
        if not (await svc.state()).name:
            raise MiniAppError("nothing is going on", key="mapp_err_step")
        if not await require_totp(callback, state, services, action="dns_record", keep_dialog=True):
            return
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, t("mapp_title"), t("mapp_step_leave"), handled=(ServiceError,)):
                now = await svc.leave(callback.from_user.id)
        except ServiceError as exc:
            await show_callback_error(callback, exc, kb.leave_keyboard(record=True))
            return
        text, markup = wizard_screen(now)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
        await svc.shown_at(_screen(callback).chat.id, _screen(callback).message_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)
