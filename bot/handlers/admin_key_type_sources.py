"""«🔧 Свои типы ключей»: a type as text, from a link or a JSON, and its test key. docs/key-types.md.

* «📝 Редактировать текстом» sends the type as a message and a ``.txt`` file and reads either back:
  every error with its line, or «было → стало» and «Сохранить». The format is
  services/key_type_document.py.
* «📥 Из ссылки или JSON» reads the client's settings of somebody's link (services/key_type_import.py).
  A link is somebody's access: the message is deleted before it is parsed, nothing of it but the
  settings goes into the FSM, a log line or the audit, and nothing is saved without a button.
* The test key («🧪»): an ordinary single key of the type for the admin, for a day, by the
  service that issues every other one — with its limits, policies and audit.

The guards and the save are bot/handlers/admin_key_types.py's.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InaccessibleMessage, Message

from bot import input_prompt
from bot.container import Services
from bot.document_input import fits_message, read_document
from bot.fsm.states import KeyTypeStates
from bot.handlers.admin_key_types import (
    INPUT,
    PENDING,
    asked_type,
    code_of,
    difference,
    drop_type_input,
    enter_types,
    enter_types_message,
    hold,
)
from bot.handlers.admin_template_text import problems_text
from bot.handlers.common import (
    answer_callback_error,
    answer_message_error,
    chosen_relay,
    config_delivery,
    profile_from_tg,
    service_error_text,
    single_key_routes,
)
from bot.key_type_texts import import_text, new_type_text
from bot.keyboards import admin_key_types as kb
from bot.messages import safe_callback_answer, safe_edit_message_text, send_config_with_qr
from bot.miniapp import put_away_open
from bot.progress import working
from bot.rate_limit import RateLimiter
from i18n import t
from models.enums import ISSUED_KEY_STATUSES, VpnKeyType
from services.document_text import DocumentError
from services.errors import InvalidOperation, NotFound
from services.key_bundles import member_of
from services.key_templates import MEMBERS, TemplateError
from services.key_titles import member_title
from services.key_type_document import type_changes, write_type
from services.key_type_import import IMPORT_MAX_BYTES, read_import
from services.key_types import OwnType, settings_of, type_version
from services.key_types_admin import KeyTypeService, usual_settings
from services.notices import with_ok
from services.relay import require_server_for_issue
from utils.formatting import h, pre

router = Router()
logger = logging.getLogger(__name__)

TEST_KEY_HOURS = 24


# ── the type as text ─────────────────────────────────────────────────────────


async def _send_text(callback: CallbackQuery, state: FSMContext, prompt: str, text: str, filename: str, *,
                     code: str | None, version: str, back: str) -> None:
    message = callback.message
    if message is None or isinstance(message, InaccessibleMessage):
        return
    await state.set_state(KeyTypeStates.document)
    await state.update_data(**{INPUT: {"code": code, "version": version, "back": back}, PENDING: None})
    await safe_callback_answer(callback)
    await safe_edit_message_text(message, prompt, reply_markup=kb.cancel_to(back))
    fits = fits_message(text)
    if fits:
        await message.answer(pre(text))
    await message.answer_document(BufferedInputFile(text.encode(), filename=filename),
                                  caption=t("tpl_doc_file_caption") if fits else t("tpl_doc_file_only"))


@router.callback_query(F.data.regexp(rf"^kt:tx:{kb.CODE}$"))
async def type_text_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The text of a type, to be changed and sent back."""
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        own = await svc.get(callback.from_user.id, code_of(callback.data, "kt:tx:"))
        await _send_text(callback, state, t("kt_doc_ask", name=h(own.name)), write_type(own), f"key-type-{own.code}.txt",
                         code=own.code, version=type_version(own), back=f"kt:c:{own.code}")
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "kt:nt")
async def type_text_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Новый → Из текста»: a sample with every setting there is."""
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        base = next(member for member in MEMBERS if member.startswith("xray_http_"))
        sample = OwnType(code="", name=t("kt_doc_new_name"), base=base, settings=usual_settings(base))
        await _send_text(callback, state, t("kt_doc_ask_new"), write_type(sample, version=False), "key-type-new.txt",
                         code=None, version="", back="kt:new")
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def review_type(
    message: Message, state: FSMContext, svc: KeyTypeService, actor: int, text: str, *, code: str | None, version: str, back: str,
    editor: bool = False,
) -> None:
    """*text* over the type *code* (None: a new one): what is wrong with it, or what it changes. *editor*:
    the page of the editor sent it and can go on with it."""
    draft = await svc.draft(actor, code, text, base=version or None)
    if draft.problems:
        await message.answer(problems_text(draft.problems), reply_markup=kb.cancel_to(back))
        return
    if draft.old is None:
        mark = await hold(state, draft.new, expected="")
        input_prompt.accepted()
        await message.answer(new_type_text(draft.new, svc.settings), reply_markup=kb.confirm_keyboard(mark, back, editor=editor))
        return
    if not type_changes(draft.old, draft.new):
        await message.answer(t("tpl_doc_same"), reply_markup=kb.cancel_to(back))
        return
    shown, markup = await difference(state, svc, draft.old, draft.new, stale=draft.stale, editor=editor)
    # The input stays open: another text gives another difference, until saved or cancelled.
    input_prompt.accepted()
    await message.answer(shown, reply_markup=markup)


@router.message(KeyTypeStates.document)
async def type_text_input(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """The text or the file: read, checked whole, shown as a difference. Nothing is saved."""
    try:
        svc = await enter_types_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        asked = await asked_type(state)
        await put_away_open(message, state)
        await state.update_data(**{PENDING: None})  # «Сохранить» under an older difference saves nothing now
        back = str(asked["back"])
        try:
            text, _entities = await read_document(message, bot)
        except DocumentError as exc:
            await message.answer(h(service_error_text(exc)), reply_markup=kb.cancel_to(back))
            return
        await review_type(message, state, svc, message.from_user.id, text, code=asked["code"], version=str(asked["version"]), back=back,
                          editor=bool(asked.get("app")))
    except Exception as exc:
        await answer_message_error(message, exc)


# ── from a link or a JSON ────────────────────────────────────────────────────


@router.callback_query((F.data == "kt:ni") | F.data.regexp(rf"^kt:im:{kb.CODE}$"))
async def type_import_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """For a new type (ni) or over the settings of one (im)."""
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        code, back = None, "kt:new"
        if callback.data != "kt:ni":
            own = await svc.get(callback.from_user.id, code_of(callback.data, "kt:im:"))
            if not settings_of(own.base):
                raise InvalidOperation("no settings to import", key="kt_card_no_settings")
            code, back = own.code, f"kt:c:{own.code}"
        await state.set_state(KeyTypeStates.source)
        await state.update_data(**{INPUT: {"code": code, "back": back}, PENDING: None})
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("kt_imp_ask"), reply_markup=kb.cancel_to(back))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _take_away(message: Message) -> None:
    """The message with somebody's access goes, whatever comes of it."""
    try:
        await message.delete()
    except TelegramAPIError:
        logger.warning("Key type import: the message with the link could not be deleted — delete it by hand")
        input_prompt.keep(await message.answer(t("kt_imp_delete_by_hand"), reply_markup=with_ok()))


@router.message(KeyTypeStates.source)
async def type_import_input(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """The link or the JSON: the message is deleted first, then read; the settings wait for a button."""
    text, unread = "", None
    try:
        text, _entities = await read_document(message, bot, max_bytes=IMPORT_MAX_BYTES)
    except DocumentError as exc:
        unread = exc
    except Exception as exc:  # the file could not be downloaded
        logger.warning("Key type import: the file could not be read: %s", type(exc).__name__)
        unread = DocumentError("not downloaded", key="kt_imp_err_unreadable")
    await _take_away(message)
    try:
        svc = await enter_types_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        asked = await asked_type(state)
        back = str(asked["back"])
        try:
            if unread is not None:
                raise unread
            found = read_import(text, await svc.limits())
            own = await svc.get(message.from_user.id, str(asked["code"])) if asked["code"] is not None else None
            if own is not None and settings_of(own.base) != settings_of(found.base):
                raise DocumentError("another base", key="kt_imp_err_base",
                                    params={"found": member_title(found.base), "base": member_title(own.base)})
        except (DocumentError, TemplateError) as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('kt_imp_again')}", reply_markup=kb.cancel_to(back))
            return
        await state.set_state(None)
        if own is None:
            mark = await hold(state, OwnType(code="", name="", base=found.base, settings=found.settings), expected="")
            await message.answer(import_text(found), reply_markup=kb.import_new_keyboard(mark))
            return
        # What the source has a say about is as it says; the rest of the type stays.
        kept = {name: value for name, value in own.settings.items() if name not in found.states}
        new, problems = await svc.problems(message.from_user.id, OwnType(
            code=own.code, name=own.name, base=own.base, settings={**kept, **found.settings},
            name_template=own.name_template, visibility=own.visibility))
        for _place, error in problems:
            raise error
        if not type_changes(own, new):
            await message.answer(f"{import_text(found)}\n\n{t('tpl_doc_same')}", reply_markup=kb.back_to(back))
            return
        shown, markup = await difference(state, svc, own, new)
        await message.answer(f"{import_text(found)}\n\n{shown}", reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


# ── a test key ───────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(rf"^kt:t:{kb.CODE}$"))
async def test_key_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Which server the test key goes to: those that issue a single key of this base now."""
    try:
        svc = await enter_types(callback, services)
        if svc is None:
            return
        await drop_type_input(state)
        own = await svc.get(callback.from_user.id, code_of(callback.data, "kt:t:"))
        direct, relays = single_key_routes(services, own.base, admin=True)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("kt_test_ask", name=h(own.name), hours=TEST_KEY_HOURS),
                                     reply_markup=kb.test_servers_keyboard(own, relays, direct=direct))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^kt:tg:{kb.CODE}:(d|\d{{1,9}})$"))
async def test_key_issue(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """The admin's own single key of the type, for a day: the ordinary way of issuing one."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.data is None or callback.message is None:
            return
        actor = callback.from_user.id
        _, _, type_code, route = callback.data.split(":")
        own = await svc.get(actor, type_code)
        relay = None
        if route != "d":
            chosen = chosen_relay(services, route)
            if chosen is None:
                raise InvalidOperation("the relay is off or gone", key="relay_unavailable")
            relay = chosen.name
        require_server_for_issue(services.relays.snapshot, relay, own.base, admin=True)
        rate_limiter.check(actor, "key_create", 20)
        await safe_callback_answer(callback)
        note = t("kt_test_note", name=own.name)
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=TEST_KEY_HOURS)).replace(microsecond=0).isoformat()
        member, owner = member_of(own.base), profile_from_tg(callback.from_user)
        async with working(callback.message, t("key_run_title"), t("key_step_create")):
            if member.key_type is VpnKeyType.XRAY:
                result = await services.xray.create_xray_key(
                    actor, owner, note, expires_at=expires_at, transport=member.transport, xhttp_profile=member.xhttp_profile,
                    relay=relay, own_type=own.code)
            else:
                result = await services.hysteria.issue(actor, owner, note, expires_at=expires_at, relay=relay, own_type=own.code)
        await safe_edit_message_text(callback.message, f"{result.config_text}\n\n{t('kt_test_check', hours=TEST_KEY_HOURS)}",
                                     reply_markup=kb.test_key_keyboard(result.key.id, own.code))
        qr_content, document = await config_delivery(services, actor, result.key, audit=False)
        await send_config_with_qr(callback.message, state, entity_id=result.key.id, qr_content=qr_content, document=document)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^kt:tr:\d{1,9}$"))
async def test_key_revoke(callback: CallbackQuery, services: Services, rate_limiter: RateLimiter) -> None:
    """«Отозвать тестовый ключ»: at once, and only a single key of an own type that is the admin's own."""
    try:
        svc = await enter_types(callback, services)
        if svc is None or callback.message is None:
            return
        actor = callback.from_user.id
        key = await services.vpn_keys.get_for_actor(actor, int(code_of(callback.data, "kt:tr:")))
        if key.owner_user_id != actor or key.own_type is None or await services.vpn_keys.in_subscription(key.id):
            raise NotFound("not a test key", key="tpl_nothing_pending")
        if key.status in ISSUED_KEY_STATUSES:
            rate_limiter.check(actor, "key_revoke", 10)
            await safe_callback_answer(callback)
            async with working(callback.message, t("key_run_title"), t("key_step_revoke")):
                if key.key_type is VpnKeyType.XRAY:
                    await services.xray.revoke_xray_key(actor, key.id)
                else:
                    await services.hysteria.revoke(actor, key.id)
        else:
            await safe_callback_answer(callback)
        there = svc.catalog.snapshot.get(key.own_type) is not None
        await safe_edit_message_text(callback.message, t("kt_test_revoked"),
                                     reply_markup=kb.back_to(f"kt:c:{key.own_type}" if there else "kt:menu"))
    except Exception as exc:
        await answer_callback_error(callback, exc)
