"""«📝 Редактировать текстом»: a template, the placeholders or the single keys as one text.

docs/key-templates.md. The format is services/template_document.py, the checks and the save
are services/key_templates_admin.KeyTemplateService (``draft*`` / ``save_*``); here are the
messages:

* the button sends the whole text twice — as a message to copy and as a ``.txt`` file (only the
  file when it does not fit one message) — and waits for it to come back either way;
* what came back is read whole: every error with its line, or what changes, the names in the
  client, and ONE «Сохранить». A document made from another state is shown against the state
  there is now, and never saved unseen;
* after the save of a template in use, «Применить к существующим» (its own plan and TOTP);
* «Сделать личный шаблон из этой подписки» on a subscription's card.

Superadmin only, private chat only; every handler checks it itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from io import BytesIO
from typing import Any

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.fsm.states import KeyTemplateStates
from bot.handlers.admin_key_templates import (
    callback_ints,
    card_text,
    choice_preview,
    drop_input,
    enter,
    enter_message,
    placeholders_text,
    singles_text,
)
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.keyboards import admin_key_templates as kb
from bot.messages import TELEGRAM_TEXT_LIMIT, safe_callback_answer, safe_edit_message_text
from i18n import t
from services.errors import InvalidOperation
from services.key_templates import (
    FACTORY_MEMBERS,
    BundleTemplate,
    TemplateError,
    dump_members,
    dump_placeholders,
    parse_members,
    parse_placeholders,
)
from services.key_templates_admin import KeyTemplateService, StaleVersion, singles_table
from services.template_document import (
    FILE_MAX_BYTES,
    Change,
    Problem,
    decode,
    placeholder_changes,
    single_changes,
    template_changes,
    template_version,
    write_placeholders,
    write_singles,
    write_template,
)
from services.template_text import LANGUAGES, from_message, own_description, plain, template_title
from utils.formatting import code, h, pre

router = Router()

# What the text is of, where «Отмена» leads and what the file is called.
TEMPLATE, NEW, PLACEHOLDERS, SINGLES = "template", "new", "placeholders", "singles"
_BACK = {NEW: "tpl:new", PLACEHOLDERS: "tpl:ph", SINGLES: "tpl:sg"}
_DOC = "tpl_doc"
_PENDING = "tpl_doc_pending"
# A longer message may be one half of a text Telegram split in two.
MESSAGE_MAX = 3900
_LIST_LIMIT = 12
_NAME_SHOWN = 60


# ── the text goes out ────────────────────────────────────────────────────────


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


async def _ask(
    callback: CallbackQuery, state: FSMContext, prompt: str, text: str, filename: str, *, what: str,
    template_id: int = 0, version: str = "",
) -> None:
    """Send *text* to be changed and wait for it."""
    message = callback.message
    if message is None or isinstance(message, InaccessibleMessage):
        return
    back = _BACK.get(what, f"tpl:t:{template_id}")
    await state.set_state(KeyTemplateStates.document)
    await state.update_data(**{_DOC: {"what": what, "id": template_id, "version": version, "back": back}, _PENDING: None})
    await safe_callback_answer(callback)
    await safe_edit_message_text(message, prompt, reply_markup=kb.input_cancel_keyboard(back))
    fits = _units(text) <= MESSAGE_MAX and len(pre(text)) <= TELEGRAM_TEXT_LIMIT
    if fits:
        await message.answer(pre(text))
    await message.answer_document(BufferedInputFile(text.encode(), filename=filename),
                                  caption=t("tpl_doc_file_caption") if fits else t("tpl_doc_file_only"))


@router.callback_query(F.data.regexp(r"^tpl:tx:\d{1,9}$"))
async def template_text_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The text of a template."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:tx:", 1)
        tpl = (await svc.template(callback.from_user.id, template_id)).template
        text = write_template(tpl, [relay.name for relay in services.relays.snapshot.relays])
        await _ask(callback, state, t("tpl_doc_ask_template", name=h(template_title(tpl))), text, f"template-{tpl.id}.txt",
                   what=TEMPLATE, template_id=tpl.id, version=template_version(tpl))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "tpl:newt")
async def template_text_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Новый → Из текста»: a sample to start from."""
    try:
        svc = await enter(callback, services)
        if svc is None:
            return
        sample = BundleTemplate(id=0, name=t("tpl_doc_new_name"), kind="basic", members=FACTORY_MEMBERS["basic"],
                                visibility="admins")
        text = write_template(sample, [relay.name for relay in services.relays.snapshot.relays], version=False)
        await _ask(callback, state, t("tpl_doc_ask_new"), text, "template-new.txt", what=NEW)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.in_({"tpl:txph", "tpl:txsg"}))
async def settings_text_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The text of the placeholders or of the single keys."""
    try:
        svc = await enter(callback, services)
        if svc is None:
            return
        if callback.data == "tpl:txph":
            await _ask(callback, state, t("tpl_doc_ask_placeholders"), write_placeholders(await svc.placeholders()),
                       "placeholders.txt", what=PLACEHOLDERS)
        else:
            await _ask(callback, state, t("tpl_doc_ask_singles"), write_singles(singles_table(await svc.single_types())),
                       "single-keys.txt", what=SINGLES)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the text comes back ──────────────────────────────────────────────────────


async def _read(message: Message, bot: Bot) -> str:
    """The text of a message or of its file; :class:`TemplateError` when there is none to read."""
    document = message.document
    if document is not None:
        too_large = TemplateError("the file is too large", key="tpl_doc_err_file_size", params={"max": FILE_MAX_BYTES // 1024})
        if (document.file_size or 0) > FILE_MAX_BYTES:
            raise too_large
        buffer = BytesIO()
        await bot.download(document, destination=buffer)
        return decode(buffer.getvalue())
    text = message.text or ""
    if not text.strip():
        raise TemplateError("no text", key="tpl_doc_err_nothing")
    if _units(text) > MESSAGE_MAX:
        raise TemplateError("maybe a half", key="tpl_doc_err_cut")
    return from_message(text, message.entities)


def problems_text(problems: Sequence[Problem]) -> str:
    lines = [t("tpl_doc_problems", count=len(problems)), ""]
    for problem in problems[:_LIST_LIMIT]:
        said = h(service_error_text(problem.error))
        lines.append(t("tpl_doc_problem", line=problem.line, text=said) if problem.line is not None
                     else t("tpl_doc_problem_whole", text=said))
    if len(problems) > _LIST_LIMIT:
        lines.append(t("aio_list_more", count=len(problems) - _LIST_LIMIT))
    return "\n".join([*lines, "", t("tpl_doc_problems_again")])


def _short(text: str, empty: str) -> str:
    text = text.replace("\n", " ")
    if not text:
        return t(empty)
    return code(text if len(text) <= _NAME_SHOWN else text[: _NAME_SHOWN - 1] + "…")


def changes_text(changes: Sequence[Change], *, names: bool) -> list[str]:
    """One line per change. *names*: an empty value is «по стилю», not «пусто»."""
    empty = "tpl_doc_by_style" if names else "tpl_doc_nothing"
    lines = []
    for change in changes[:_LIST_LIMIT]:
        if change.what == "field":
            described = change.name in ("description", "description_en")
            name = t(f"tpl_doc_field_{change.name}").partition("|")[0] if described or change.name in (
                "name", "kind", "visibility") else change.name
            old, new = (plain(change.old), plain(change.new)) if described else (change.old, change.new)
            missing = "tpl_desc_auto" if described else "tpl_doc_nothing"
            lines.append(t("tpl_doc_diff_field", name=h(name), old=_short(old, missing), new=_short(new, missing)))
        elif change.what == "order":
            order = change.new.split("\n")
            shown = [*order[:_LIST_LIMIT], *(["…"] if len(order) > _LIST_LIMIT else [])]
            lines.append(t("tpl_doc_diff_order", order=h("; ".join(shown))))
        else:
            lines.append(t(f"tpl_doc_diff_{change.what}", name=h(change.name), old=_short(change.old, empty),
                           new=_short(change.new, empty)))
    if len(changes) > _LIST_LIMIT:
        lines.append(t("aio_list_more", count=len(changes) - _LIST_LIMIT))
    return lines


def _needs_apply(changes: Sequence[Change]) -> bool:
    """Whether the issued subscriptions differ from the template after the save: other keys, another style."""
    return any(change.what in ("added", "removed") or change.name == "kind" for change in changes)


async def _review_template(
    message: Message, state: FSMContext, services: Services, svc: KeyTemplateService, actor: int,
    text: str, doc: dict[str, Any], *, stale: bool = False,
) -> None:
    template_id = int(doc["id"]) or None
    draft = await svc.draft(actor, template_id, text, base=str(doc.get("version") or "") or None)
    back = kb.input_cancel_keyboard(str(doc["back"]))
    if draft.problems:
        await message.answer(problems_text(draft.problems), reply_markup=back)
        return
    changes = template_changes(draft.old, draft.new) if draft.old is not None else []
    if draft.old is not None and not changes:
        await message.answer(t("tpl_doc_same"), reply_markup=back)
        return
    for language in LANGUAGES:
        before = own_description(draft.old, language) if draft.old is not None else ""
        if own_description(draft.new, language) != before and draft.new.members:
            await message.answer((await choice_preview(services, svc, actor, draft.new, language))[0])
    title = h(template_title(draft.new))
    blocks: list[str] = []
    if draft.old is None:
        blocks.append("\n".join([t("tpl_doc_diff_new", name=title), t(
            "tpl_doc_fields", kind=t(f"bundle_kind_{draft.new.kind}"), who=t(f"tpl_vis_{draft.new.visibility}"))]))
    else:
        if draft.stale or stale:
            blocks.append(t("tpl_doc_stale"))
        blocks.append("\n".join([t("tpl_doc_diff_title", name=title), "", *changes_text(changes, names=True)]))
    preview = await svc.preview(draft.new)
    if preview:
        shown = [f"{i}. {code(name) if name else t('tpl_preview_empty')}" for i, (_, name) in enumerate(preview[:_LIST_LIMIT], 1)]
        if len(preview) > _LIST_LIMIT:
            shown.append(t("aio_list_more", count=len(preview) - _LIST_LIMIT))
        blocks.append("\n".join([t("tpl_doc_names"), *shown]))
    if draft.renames:
        blocks.append(t("tpl_doc_renames", count=draft.subscriptions))
    if draft.subscriptions and _needs_apply(changes):
        blocks.append(t("tpl_doc_apply_later", count=draft.subscriptions))
    new = draft.new
    # The input stays open: another text gives another difference, until saved or cancelled.
    await state.update_data(**{_PENDING: {
        "what": doc["what"], "expected": draft.version, "back": doc["back"], "id": new.id, "name": new.name, "kind": new.kind,
        "visibility": new.visibility, "description": new.description, "description_en": new.description_en,
        "members": dump_members(new.members)}})
    await message.answer("\n\n".join(blocks), reply_markup=kb.document_confirm_keyboard(str(doc["back"])))


async def _review_settings(
    message: Message, state: FSMContext, svc: KeyTemplateService, actor: int, text: str, doc: dict[str, Any],
) -> None:
    changes: list[Change]
    pending: Any
    if doc["what"] == PLACEHOLDERS:
        placeholders = await svc.draft_placeholders(actor, text)
        problems, version, stale = placeholders.problems, placeholders.version, placeholders.stale
        changes, pending = placeholder_changes(placeholders.old, placeholders.new), dump_placeholders(placeholders.new)
    else:
        singles = await svc.draft_singles(actor, text)
        problems, version, stale = singles.problems, singles.version, singles.stale
        changes, pending = single_changes(singles.old, singles.new), {m: list(value) for m, value in singles.new.items()}
    back = kb.input_cancel_keyboard(str(doc["back"]))
    if problems:
        await message.answer(problems_text(problems), reply_markup=back)
        return
    if not changes:
        await message.answer(t("tpl_doc_same"), reply_markup=back)
        return
    await state.update_data(**{_PENDING: {"what": doc["what"], "expected": version, "back": doc["back"], "new": pending}})
    title = t("tpl_doc_diff_title", name=t(f"tpl_doc_diff_{doc['what']}"))
    blocks = [*([t("tpl_doc_stale")] if stale else []),
              "\n".join([title, "", *changes_text(changes, names=doc["what"] == SINGLES)])]
    await message.answer("\n\n".join(blocks), reply_markup=kb.document_confirm_keyboard(str(doc["back"])))


@router.message(KeyTemplateStates.document)
async def document_input(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """The text or the file: read, checked whole, shown as a difference. Nothing is saved."""
    try:
        svc = await enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        doc: Any = (await state.get_data()).get(_DOC)
        if not isinstance(doc, dict):
            await state.set_state(None)
            raise InvalidOperation("nothing is being edited", key="tpl_nothing_pending")
        await state.update_data(**{_PENDING: None})  # «Сохранить» under an older difference saves nothing now
        try:
            text = await _read(message, bot)
        except TemplateError as exc:
            await message.answer(h(service_error_text(exc)), reply_markup=kb.input_cancel_keyboard(str(doc["back"])))
            return
        if doc["what"] in (TEMPLATE, NEW):
            await _review_template(message, state, services, svc, message.from_user.id, text, doc)
        else:
            await _review_settings(message, state, svc, message.from_user.id, text, doc)
    except Exception as exc:
        await answer_message_error(message, exc)


def _pending_template(pending: dict[str, Any], old: BundleTemplate | None) -> BundleTemplate:
    return BundleTemplate(
        id=int(pending["id"]), name=str(pending["name"]), kind=str(pending["kind"]), members=parse_members(str(pending["members"])),
        slug=old.slug if old is not None else None, description=str(pending["description"]),
        visibility=str(pending["visibility"]), description_en=str(pending["description_en"]))


async def _save_template(
    callback: CallbackQuery, state: FSMContext, services: Services, svc: KeyTemplateService, actor: int, pending: dict[str, Any],
) -> None:
    row = await svc.template(actor, int(pending["id"])) if pending["id"] else None
    new = _pending_template(pending, row.template if row is not None else None)
    try:
        saved = await svc.save_draft(actor, new, expected=str(pending["expected"]))
    except StaleVersion:
        # Changed while the difference was on the screen: the difference with what there is now.
        await safe_callback_answer(callback, t("tpl_doc_err_stale"), show_alert=True)
        if isinstance(callback.message, InaccessibleMessage) or callback.message is None:
            return
        await _review_template(callback.message, state, services, svc, actor, write_template(new, [], version=False),
                               {"what": TEMPLATE, "id": new.id, "back": pending["back"]}, stale=True)
        return
    await drop_input(state)
    await state.update_data(**{_PENDING: None, _DOC: None})
    await safe_callback_answer(callback, t("tpl_saved"))
    now = await svc.template(actor, saved.id)
    if row is not None and now.subscriptions and _needs_apply(template_changes(row.template, saved)):
        await safe_edit_message_text(
            callback.message, t("tpl_doc_saved_apply", name=h(template_title(saved)), count=now.subscriptions),
            reply_markup=kb.document_saved_keyboard(saved.id, now.subscriptions))
        return
    await safe_edit_message_text(callback.message, card_text(now, await svc.preview(saved)),
                                 reply_markup=kb.template_card_keyboard(now))


async def _settings_again(
    callback: CallbackQuery, state: FSMContext, svc: KeyTemplateService, actor: int, pending: dict[str, Any],
) -> None:
    """Changed while the difference was on the screen: the difference with what there is now."""
    await safe_callback_answer(callback, t("tpl_doc_err_stale"), show_alert=True)
    if callback.message is None or isinstance(callback.message, InaccessibleMessage):
        return
    text = (write_placeholders(parse_placeholders(str(pending["new"]))) if pending["what"] == PLACEHOLDERS
            else write_singles(_pending_singles(pending)))
    await _review_settings(callback.message, state, svc, actor, text, pending)


def _pending_singles(pending: dict[str, Any]) -> dict[str, tuple[str, str | None]]:
    return {str(m): (str(who), str(name) if name is not None else None) for m, (who, name) in pending["new"].items()}


async def _save_settings(svc: KeyTemplateService, actor: int, pending: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Saved; the screen to show then."""
    expected = str(pending["expected"])
    if pending["what"] == PLACEHOLDERS:
        await svc.save_placeholders(actor, parse_placeholders(str(pending["new"])), expected=expected)
        items = await svc.placeholders()
        return placeholders_text(items), kb.placeholders_keyboard(items)
    await svc.save_singles(actor, _pending_singles(pending), expected=expected)
    singles = await svc.single_types()
    return singles_text(singles), kb.singles_keyboard(singles)


@router.callback_query(F.data == "tpl:txok")
async def document_save(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Сохранить» under the difference: exactly what it showed, over exactly what it was shown against."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        pending: Any = (await state.get_data()).get(_PENDING)
        if not isinstance(pending, dict):
            raise InvalidOperation("nothing to confirm", key="tpl_nothing_pending")
        if pending["what"] in (TEMPLATE, NEW):
            await _save_template(callback, state, services, svc, callback.from_user.id, pending)
            return
        try:
            text, markup = await _save_settings(svc, callback.from_user.id, pending)
        except StaleVersion:
            await _settings_again(callback, state, svc, callback.from_user.id, pending)
            return
        await drop_input(state)
        await state.update_data(**{_PENDING: None, _DOC: None})
        await safe_callback_answer(callback, t("tpl_saved"))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── a subscription's own template ────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^bundle:personal:\d{1,9}$"))
async def personal_template(callback: CallbackQuery, services: Services) -> None:
    """A template of this subscription's keys, and only it on that template: nothing it serves changes."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (bundle_id,) = callback_ints(callback.data, "bundle:personal:", 1)
        made = await svc.personal(callback.from_user.id, bundle_id)
        await safe_callback_answer(callback)
        row = await svc.template(callback.from_user.id, made.id)
        await safe_edit_message_text(
            callback.message, f"{t('tpl_personal_done')}\n\n{card_text(row, await svc.preview(row.template))}",
            reply_markup=kb.template_card_keyboard(row))
    except Exception as exc:
        await answer_callback_error(callback, exc)
