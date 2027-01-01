"""«🧩 Шаблоны» — the admin's subscription templates, placeholders and single keys.

docs/key-templates.md. Opened from «🔗 All-in-One». The logic is
services/key_templates_admin.KeyTemplateService; here are the screens:

* the list, a template's card (its members and a preview of the names a sample key
  gets); new: empty or a factory composition; copy, rename, who sees it, its style, the
  default, «↩️ Вернуть заводской вид» of the two seeded ones;
* its description on the choice screen, one per language: the current text is sent to be
  copied and changed, then the whole screen is shown as a user will see it, then saved;
* the members editor: add (the key, then its servers), another key or other servers in the
  place of one, up / down, a member's name template, back to the style's name, remove. Every
  button that changes one says which list it was drawn from: over another one it is refused;
* the order of the keys on several servers;
* «применить к существующим (N)», «перенести подписки» and the delete of a template in
  use (a move, then the delete): a dry-run plan first (what each subscription gets
  created / revoked), then «Выполнить» — dangerous (TOTP, ``key_templates_apply``), run in
  the background through the SAME runner as the All-in-One bulk run (one at a time), with
  the same progress message and report, continued after a restart of the bot;
* a change of the names or of the order of a template in use asks first: its subscriptions
  show it at their next fetch;
* the placeholders and the single key types (who may issue each, its name).

Superadmin only, and inert while ``SUBSCRIPTION_ENABLED`` is false; every handler
checks both itself, so a replayed callback is refused, not just hidden.
"""

from __future__ import annotations

import logging
import re
import secrets
from dataclasses import replace
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot import input_prompt
from bot.bundle_choice import automatic_description, choice_text, offered_now, screen_context
from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.fsm.states import KeyTemplateStates
from bot.guards import require_superadmin
from bot.handlers.admin_bundles import (
    BULK_OP,
    ProgressReporter,
    drop_run,
    lost_members_block,
    planning,
    reconcile_issue_blocks,
    reconcile_plan_steps_text,
    reconcile_report_text,
    run_bulk,
    run_reconcile,
    runner,
)
from bot.handlers.admin_servers import SERVER_RUNS, resume_server_run
from bot.handlers.common import (
    InvalidCallbackData,
    answer_callback_error,
    answer_message_error,
    recipient_locale,
    service_error_text,
)
from bot.keyboards import admin_key_templates as kb
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.miniapp import put_away_open
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import Timer
from bot.stored_message import StoredMessage
from bot.totp_gate import require_totp
from i18n import t, use_locale
from services.errors import InvalidOperation, ServiceError
from services.key_bundles import ReconcileOutcome, ReconcileResult, ReconcileSummary
from services.key_templates import (
    AUTO_MAX,
    AUTO_MEMBERS,
    BUILTIN_PLACEHOLDERS,
    MEMBERS,
    ORDER_PROTOCOL,
    ORDER_SERVER,
    PLACEHOLDER_NAME_RE,
    ROUTE_DIRECT,
    VISIBILITIES,
    BundleTemplate,
    Placeholder,
    TemplateMember,
    dump_members,
    members_mark,
    named_servers,
    parse_members,
    route_servers,
    servers_route,
)
from services.key_templates_admin import (
    KeyTemplateService,
    NeedsConfirmation,
    SingleType,
    TemplateRow,
    style_name_text,
)
from services.key_titles import member_title, own_types, slot_title
from services.template_document import template_version
from services.template_text import DESCRIPTION_MAX, LANGUAGES, from_message, own_description, plain, template_title
from services.tracked_ops import TrackedOp
from utils.formatting import code, h, pre

router = Router()
logger = logging.getLogger(__name__)

_PENDING = "tpl_pending"
_PENDING_DESCRIPTION = "tpl_pending_description"
# The servers being ticked: {"mark", "id", "index" (None: a new key), "member", "chosen", "back"}.
_PICK = "tpl_pick"
_LIST_LIMIT = 15
_PREVIEW_LIMIT = 20
_DESCRIPTION_SHOWN = 120
_INPUT_MAX = 400
# «имя = значение» or «имя@сервер = значение» (сервер: main or a relay's name).
_PH_INPUT_RE = re.compile(r"^\s*([a-z][a-z0-9_]{0,23})(?:@([a-z0-9][a-z0-9-]{0,31}))?\s*=\s*(.*?)\s*$", re.DOTALL)


# ── guards and parsing ───────────────────────────────────────────────────────


async def enter(callback: CallbackQuery, services: Services) -> KeyTemplateService | None:
    """The common checks of every button: private chat, superadmin, the feature on."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return None
    if callback.from_user is None or callback.message is None or callback.data is None:
        return None
    await require_superadmin(services, callback.from_user.id)
    require_subscription_ui(services)
    if services.key_templates is None:
        raise InvalidOperation("templates are not available", key="tpl_unavailable")
    return services.key_templates


async def enter_message(message: Message, state: FSMContext, services: Services) -> KeyTemplateService | None:
    if message.from_user is None:
        return None
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return None
    await require_superadmin(services, message.from_user.id)
    require_subscription_ui(services)
    if services.key_templates is None:
        await state.clear()
        raise InvalidOperation("templates are not available", key="tpl_unavailable")
    return services.key_templates


def callback_ints(data: str, prefix: str, count: int) -> list[int]:
    """``<prefix>:<n>[:<n>…]`` → the *count* numbers; anything else is a bad button."""
    rest = data.removeprefix(prefix)
    parts = rest.split(":") if rest != data else []
    if len(parts) != count or not all(p.isdigit() and len(p) <= 9 for p in parts):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return [int(p) for p in parts]


async def drop_input(state: FSMContext | None) -> None:
    """Leaving a prompt by a button ends its input (the dialog is this section's own)."""
    if state is None:
        return
    current = await state.get_state()
    if current is not None and current.startswith(KeyTemplateStates.__name__):
        await state.set_state(None)


def _member_index(template: BundleTemplate, index: int) -> int:
    if not 0 <= index < len(template.members):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return index


def _same_list(template: BundleTemplate, index: int, mark: str) -> int:
    """*index* of a button drawn over the very list there is now. Anything else — the list has
    changed, or the button is of a bot that marked none — may mean another key: refused."""
    if not 0 <= index < len(template.members) or mark != members_mark(template.members):
        raise InvalidOperation("the list has changed", key="tpl_err_moved")
    return index


# ── text ─────────────────────────────────────────────────────────────────────


def menu_text(rows: list[TemplateRow]) -> str:
    lines = [t("tpl_menu_title"), "", t("tpl_menu_intro"), ""]
    for row in rows:
        tpl = row.template
        lines.append(t("tpl_menu_row", marks="⭐ " if tpl.is_default else "", name=h(template_title(tpl)),
                       who=t(f"tpl_vis_{tpl.visibility}"), count=row.subscriptions)
                     + (f" — {t('tpl_empty_mark')}" if not tpl.members else ""))
    return "\n".join(lines)


def _member_line(i: int, template: BundleTemplate, member: TemplateMember) -> str:
    own = own_types().of(member.member)
    text = own.name_template if own is not None else None
    if member.name is not None:
        name = code(member.name)
    else:  # by the type's own name template, else by the style
        name = t("tpl_name_type", text=code(text)) if text else t("tpl_name_style", text=code(
            style_name_text(template.kind, own.base if own is not None else member.member)))
    return f"{i}. {h(member_title(member.member))} · {h(kb.route_label(member.route))} — {name}"


def _preview_line(slot: str, name: str) -> str:
    member, _, server = slot.partition("@")
    where = kb.server_label(None if server == "main" else server)
    return f"• {h(member_title(member))} · {h(where)}: {code(name) if name else t('tpl_preview_empty')}"


def _description_line(template: BundleTemplate, language: str) -> str:
    """«📝 RU: …» on the card: the words of the admin's description, or that it is automatic."""
    own = plain(own_description(template, language)).replace("\n", " ")
    shown = own if len(own) <= _DESCRIPTION_SHOWN else own[: _DESCRIPTION_SHOWN - 1] + "…"
    return t("tpl_card_desc", language=language.upper(), text=h(shown) if own else t("tpl_desc_auto"))


def card_text(row: TemplateRow, preview: list[tuple[str, str]]) -> str:
    tpl = row.template
    lines = [
        t("tpl_card_title", name=h(template_title(tpl))),
        *[_description_line(tpl, language) for language in LANGUAGES],
        "",
        t("tpl_card_fields", kind=t(f"bundle_kind_{tpl.kind}"), order=t(f"tpl_order_{tpl.order}"),
          who=t(f"tpl_vis_{tpl.visibility}"), default=t("tpl_yes") if tpl.is_default else t("tpl_no"),
          count=row.subscriptions),
        *([f"<i>{t('tpl_order_one_server')}</i>"] if tpl.members and not tpl.order_matters else []),
        "",
    ]
    if tpl.members:
        lines += [
            t("tpl_card_members"),
            *[_member_line(i, tpl, m) for i, m in enumerate(tpl.members, start=1)],
            "",
            t("tpl_card_preview"),
            *[_preview_line(slot, name) for slot, name in preview[:_PREVIEW_LIMIT]],
        ]
    else:
        lines.append(t("tpl_card_empty"))
    if len(preview) > _PREVIEW_LIMIT:
        lines.append(t("aio_list_more", count=len(preview) - _PREVIEW_LIMIT))
    if row.subscriptions:
        lines += ["", t("tpl_card_in_use", count=row.subscriptions)]
    return "\n".join(lines)


def placeholders_help(custom: list[Placeholder]) -> str:
    names = ", ".join(code("{" + p + "}") for p in (*BUILTIN_PLACEHOLDERS, "rand:N"))
    own = ", ".join(code("{" + p.name + "}") for p in custom) or t("none")
    return t("tpl_name_help", builtin=names, own=own)


def plan_text(title: str, summary: ReconcileSummary) -> str:
    """What a confirmed run would do, per subscription: the keys created / revoked."""
    planned = summary.with_outcome(ReconcileOutcome.PLANNED)
    parts = [t(
        "tpl_plan_header", title=h(title), total=len(summary.results), planned=len(planned),
        create=summary.keys_to_create, delete=summary.keys_to_delete,
        noop=len(summary.with_outcome(ReconcileOutcome.NOOP)),
        skipped=len(summary.with_outcome(ReconcileOutcome.SKIPPED)),
    )]
    parts.extend(lost_members_block(summary))
    if planned:
        lines = [_plan_line(result) for result in planned]
        shown = lines[:_LIST_LIMIT]
        if len(lines) > _LIST_LIMIT:
            shown.append(t("aio_list_more", count=len(lines) - _LIST_LIMIT))
        parts.append("\n".join([t("tpl_plan_changes"), *shown]))
    parts.extend(reconcile_issue_blocks(summary))
    if planned:
        parts.append(t("tpl_plan_note"))
        parts.append(reconcile_plan_steps_text())
    else:
        parts.append(t("aio_plan_nothing"))
    return "\n\n".join(parts)


def _plan_line(result: ReconcileResult) -> str:
    created = ", ".join(f"+{slot_title(name)}" for name in result.to_create)
    deleted = ", ".join(f"−{slot_title(name)}" for name in result.to_delete)
    change = "; ".join(part for part in (created, deleted) if part) or t("tpl_plan_only_template")
    return f"• {h(t('bundle_title', id=result.display_no))}: {h(change)}"


# ── the list and a template ──────────────────────────────────────────────────


@router.callback_query(F.data == "tpl:menu")
async def tpl_menu(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The templates, the placeholders and the single keys."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        await drop_input(state)
        rows = await svc.templates(callback.from_user.id)
        await safe_callback_answer(callback)
        await put_away_open(callback.message, state)
        await safe_edit_message_text(callback.message, menu_text(rows), reply_markup=kb.templates_menu_keyboard(rows))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def show_card(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, actor: int,
                     template_id: int, prefix: str = "") -> None:
    row = await svc.template(actor, template_id)
    text = card_text(row, await svc.preview(row.template))
    await safe_edit_message_text(message, f"{prefix}\n\n{text}" if prefix else text,
                                 reply_markup=kb.template_card_keyboard(row, editor=await svc.has_editor()))


@router.callback_query(F.data.startswith("tpl:t:"))
async def tpl_card(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """A template's card: fields, members, the preview of the names."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await drop_input(state)
        (template_id,) = callback_ints(callback.data, "tpl:t:", 1)
        await safe_callback_answer(callback)
        await put_away_open(callback.message, state)
        await show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "tpl:new")
async def tpl_new(callback: CallbackQuery, services: Services) -> None:
    """A new template: what to start from."""
    try:
        svc = await enter(callback, services)
        if svc is None:
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_new_ask"), reply_markup=kb.new_template_keyboard(editor=await svc.has_editor()))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:newb:(empty|basic|extended)$"))
async def tpl_new_from(callback: CallbackQuery, services: Services) -> None:
    """Make it: empty, or with a factory composition; only the admins see it at first."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        made = await svc.create_from(callback.from_user.id, callback.data.removeprefix("tpl:newb:"))
        await safe_callback_answer(callback, t("tpl_created"))
        await show_card(callback.message, svc, callback.from_user.id, made.id, t("tpl_created_hidden"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:copy:"))
async def tpl_copy(callback: CallbackQuery, services: Services) -> None:
    """A copy of this template (names by the style stay by the style)."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:copy:", 1)
        made = await svc.copy(callback.from_user.id, template_id)
        await safe_callback_answer(callback, t("tpl_created"))
        await show_card(callback.message, svc, callback.from_user.id, made.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:vis:"))
async def tpl_visibility(callback: CallbackQuery, services: Services) -> None:
    """Who sees the template in «Создать ключ»: every approved user ⇄ the admins."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:vis:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        other = next(v for v in VISIBILITIES if v != row.template.visibility)
        await svc.update(callback.from_user.id, template_id, visibility=other)
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:kind:"))
async def tpl_kind(callback: CallbackQuery, services: Services) -> None:
    """The template's style (basic ⇄ extended): the names by default and the kind its
    NEW subscriptions get; existing ones change kind only through «применить»."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:kind:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        tpl = row.template
        await svc.update(callback.from_user.id, template_id, kind="basic" if tpl.kind == "extended" else "extended")
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:ord:\d{1,9}:[sp]$"))
async def tpl_order(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """How the keys on several servers stand: by server or by protocol. The issued subscriptions
    show it at their next fetch, so with any the change waits for «Сохранить»."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, letter = callback.data.split(":")
        order = ORDER_PROTOCOL if letter == "p" else ORDER_SERVER
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        if not await _save(callback, state, svc, tpl, order=order):
            return
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, tpl.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:def:"))
async def tpl_default(callback: CallbackQuery, services: Services) -> None:
    """The default: what «Создать ключ» offers first."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:def:", 1)
        await svc.set_default(callback.from_user.id, template_id)
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _show_auto(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, row: TemplateRow) -> None:
    keys = svc.auto_keys(row.template)
    text = "\n\n".join([
        t("tpl_auto_title", name=h(template_title(row.template))),
        t("tpl_auto_about", names=", ".join(t(f"tpl_member_{m}") for m in MEMBERS if m in AUTO_MEMBERS), count=AUTO_MAX),
        t("tpl_auto_keys" if keys > 1 else "tpl_auto_few", count=keys),
        t("tpl_auto_now_on" if row.template.auto else "tpl_auto_now_off", count=row.subscriptions),
    ])
    await safe_edit_message_text(message, text, reply_markup=kb.template_auto_keyboard(row.template))


@router.callback_query(F.data.regexp(r"^tpl:au:\d{1,9}$"))
async def tpl_auto(callback: CallbackQuery, services: Services) -> None:
    """«⚡️ Авто» of a template: what it does and the switch."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:au:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        await safe_callback_answer(callback)
        await _show_auto(callback.message, svc, row)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:aus:\d{1,9}:[01]$"))
async def tpl_auto_set(callback: CallbackQuery, services: Services) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        template_id, on = callback_ints(callback.data, "tpl:aus:", 2)
        row = await svc.set_auto(callback.from_user.id, template_id, bool(on))
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_auto(callback.message, svc, row)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:rst:\d{1,9}$"))
async def tpl_restore_ask(callback: CallbackQuery, services: Services) -> None:
    """«↩️ Вернуть заводской вид» of a seeded template: what changes, then the confirmation."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:rst:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        text = t("tpl_restore_ask", name=h(template_title(row.template)))
        if row.subscriptions:
            text += "\n\n" + t("tpl_restore_in_use", count=row.subscriptions)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=kb.template_restore_keyboard(template_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:rstok:\d{1,9}$"))
async def tpl_restore(callback: CallbackQuery, services: Services) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:rstok:", 1)
        await svc.restore(callback.from_user.id, template_id)
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, template_id, t("tpl_restored"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── delete ───────────────────────────────────────────────────────────────────


async def _show_delete(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, actor: int,
                       template_id: int) -> None:
    """The next step of a delete: another default, where its subscriptions go, or the confirmation."""
    rows = await svc.templates(actor)
    row = next((row for row in rows if row.template.id == template_id), None)
    if row is None:
        raise InvalidOperation("template gone", key="tpl_err_missing")
    if len(rows) == 1:
        raise InvalidOperation("the last template", key="tpl_err_last")
    name = h(template_title(row.template))
    targets = [r.template for r in rows if r.template.id != template_id and r.template.members]
    if (row.template.is_default or row.subscriptions) and not targets:
        raise InvalidOperation("no template to use instead", key="tpl_err_no_target")
    if row.template.is_default:
        text, markup = t("tpl_delete_default_ask", name=name), kb.targets_keyboard(template_id, targets, "tpl:dd")
    elif row.subscriptions:
        text = t("tpl_delete_move_ask", name=name, count=row.subscriptions)
        markup = kb.targets_keyboard(template_id, targets, "tpl:dmp", label="btn_tpl_delete_move", count=row.subscriptions)
    else:
        text, markup = t("tpl_delete_ask", name=name), kb.template_delete_keyboard(template_id)
    await safe_edit_message_text(message, text, reply_markup=markup)


@router.callback_query(F.data.startswith("tpl:del:"))
async def tpl_delete_ask(callback: CallbackQuery, services: Services) -> None:
    """«🗑 Удалить»: the first of :func:`_show_delete`'s steps."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:del:", 1)
        await _show_delete(callback.message, svc, callback.from_user.id, template_id)
        await safe_callback_answer(callback)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:dd:\d{1,9}:\d{1,9}$"))
async def tpl_delete_default(callback: CallbackQuery, services: Services) -> None:
    """The delete of the default template: another one becomes the default, then the next step."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        template_id, new_default = callback_ints(callback.data, "tpl:dd:", 2)
        if template_id == new_default:
            raise InvalidCallbackData(t("invalid_callback_btn"))
        await svc.set_default(callback.from_user.id, new_default)
        await _show_delete(callback.message, svc, callback.from_user.id, template_id)
        await safe_callback_answer(callback, t("tpl_saved"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:delok:"))
async def tpl_delete(callback: CallbackQuery, services: Services) -> None:
    """Delete a template no subscription uses. One that got a subscription or became the
    default since the button was drawn goes back to the step that handles it."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:delok:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        if row.template.is_default or row.subscriptions:
            await _show_delete(callback.message, svc, callback.from_user.id, template_id)
            await safe_callback_answer(callback)
            return
        await svc.delete(callback.from_user.id, template_id)
        rows = await svc.templates(callback.from_user.id)
        await safe_callback_answer(callback, t("tpl_deleted"))
        await safe_edit_message_text(callback.message, menu_text(rows), reply_markup=kb.templates_menu_keyboard(rows))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── typed name ───────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^tpl:ed:\d{1,9}:n$"))
async def tpl_edit_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask for the new name."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        row = await svc.template(callback.from_user.id, int(callback.data.split(":")[2]))
        await state.set_state(KeyTemplateStates.name)
        await state.update_data(tpl_id=row.template.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_name_ask"),
                                     reply_markup=kb.input_cancel_keyboard(f"tpl:t:{row.template.id}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTemplateStates.name)
async def tpl_name_input(message: Message, state: FSMContext, services: Services) -> None:
    try:
        svc = await enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        template_id = int((await state.get_data()).get("tpl_id") or 0)
        try:
            await svc.update(message.from_user.id, template_id, name=(message.text or "")[:_INPUT_MAX])
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}",
                                 reply_markup=kb.input_cancel_keyboard(f"tpl:t:{template_id}"))
            return
        await state.set_state(None)
        row = await svc.template(message.from_user.id, template_id)
        await message.answer(card_text(row, await svc.preview(row.template)), reply_markup=kb.template_card_keyboard(row, editor=await svc.has_editor()))
    except Exception as exc:
        await answer_message_error(message, exc)


# ── the description on the choice screen ─────────────────────────────────────


@router.callback_query(F.data.regexp(r"^tpl:ed:\d{1,9}:d$"))
async def tpl_description(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """«📝 Описание»: in which language."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await drop_input(state)
        tpl = (await svc.template(callback.from_user.id, int(callback.data.split(":")[2]))).template
        text = "\n".join([t("tpl_desc_title", name=h(template_title(tpl))), "", t("tpl_desc_intro"), "",
                          *[_description_line(tpl, language) for language in LANGUAGES]])
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, text, reply_markup=kb.description_keyboard(tpl))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:dl:\d{1,9}:(ru|en)$"))
async def tpl_description_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Send the current text (the admin's, else the automatic one) to copy, and ask for the new one."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, language = callback.data.split(":")
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        current = own_description(tpl, language)
        if not current:
            available, relays = await screen_context(services)
            with use_locale(language):
                current = automatic_description(tpl, available, relays)
        await state.set_state(KeyTemplateStates.description)
        await state.update_data(tpl_id=tpl.id, tpl_lang=language)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, t("tpl_desc_ask", language=t(f"tpl_lang_{language}"), max=DESCRIPTION_MAX),
            reply_markup=kb.description_input_keyboard(tpl, language),
        )
        if current and isinstance(callback.message, Message):
            await callback.message.answer(pre(current))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:da:\d{1,9}:(ru|en)$"))
async def tpl_description_auto(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """«↩️ Вернуть автоматическое»."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await drop_input(state)
        _, _, raw_id, language = callback.data.split(":")
        await svc.set_description(callback.from_user.id, int(raw_id), language, "")
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, int(raw_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def choice_preview(services: Services, svc: KeyTemplateService, actor: int, template: BundleTemplate,
                          language: str) -> tuple[str, bool]:
    """The choice screen in *language* with *template* as it would be saved, as the people it
    is meant for see it; and whether it is on their screen now."""
    available, relays = await screen_context(services)
    templates = [template if row.template.id == template.id else row.template for row in await svc.templates(actor)]
    if template.visibility == "approved":
        templates = [tpl for tpl in templates if tpl.visibility == "approved"]
    shown = offered_now(templates, available, relays)
    offered = any(tpl.id == template.id for tpl in shown)
    with use_locale(language):
        return choice_text(shown if offered else [*shown, template], available, relays), offered


@router.message(KeyTemplateStates.description)
async def tpl_desc_input(message: Message, state: FSMContext, services: Services) -> None:
    """The typed description: checked, then the whole screen as a user will see it, and «Сохранить»."""
    try:
        svc = await enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        data = await state.get_data()
        template_id, language = int(data.get("tpl_id") or 0), str(data.get("tpl_lang") or "")
        text = from_message(message.text or "", message.entities)
        try:
            tpl = await svc.with_description(message.from_user.id, template_id, language, text)
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}",
                                 reply_markup=kb.input_cancel_keyboard(f"tpl:ed:{template_id}:d"))
            return
        screen, offered = await choice_preview(services, svc, message.from_user.id, tpl, language)
        # The input stays open: another text gives another preview, until saved or cancelled.
        await state.update_data(**{_PENDING_DESCRIPTION: {
            "id": template_id, "language": language, "text": own_description(tpl, language)}})
        input_prompt.accepted()
        await message.answer(screen)
        ask = t("tpl_desc_confirm")
        await message.answer(ask if offered else f"{ask}\n\n{t('tpl_desc_not_offered')}",
                             reply_markup=kb.description_confirm_keyboard(template_id))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(r"^tpl:ds:\d{1,9}$"))
async def tpl_description_save(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Сохранить» under the preview: the text it showed (checked again)."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:ds:", 1)
        pending: Any = (await state.get_data()).get(_PENDING_DESCRIPTION)
        if not isinstance(pending, dict) or pending.get("id") != template_id:
            raise InvalidOperation("nothing to confirm", key="tpl_nothing_pending")
        await svc.set_description(callback.from_user.id, template_id, str(pending.get("language")), str(pending.get("text")))
        await drop_input(state)
        await state.update_data(**{_PENDING_DESCRIPTION: None})
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── members ──────────────────────────────────────────────────────────────────


async def _show_members(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, actor: int,
                        template_id: int, prefix: str = "") -> None:
    tpl = (await svc.template(actor, template_id)).template
    lines = [t("tpl_members_title", name=h(template_title(tpl))), "",
             *[_member_line(i, tpl, m) for i, m in enumerate(tpl.members, start=1)], "", t("tpl_members_hint")]
    text = "\n".join(lines)
    await safe_edit_message_text(message, f"{prefix}\n\n{text}" if prefix else text,
                                 reply_markup=kb.members_keyboard(tpl))


def _pending(template: BundleTemplate, *, members: list[TemplateMember] | None = None, order: str | None = None) -> dict[str, Any]:
    """A change of *template* that waits for «Сохранить»: over the very state it was made from."""
    return {"id": template.id, "members": dump_members(members) if members is not None else None, "order": order,
            "expected": template_version(template)}


async def _save(
    callback: CallbackQuery, state: FSMContext | None, svc: KeyTemplateService, template: BundleTemplate, *,
    members: list[TemplateMember] | None = None, order: str | None = None,
) -> bool:
    """Save *members* or *order* over *template*; True: saved. A change of the names or the order of
    the keys of a template in use asks first — it waits in the FSM data for «Сохранить» (``tpl:cf``)."""
    if callback.from_user is None:
        return False
    try:
        await svc.update(callback.from_user.id, template.id, members=members, order=order,
                         expected=template_version(template))
    except NeedsConfirmation as exc:
        if state is None:
            raise
        await state.update_data(**{_PENDING: _pending(template, members=members, order=order)})
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_confirm_names", count=exc.count),
                                     reply_markup=kb.template_confirm_names_keyboard(template.id))
        return False
    return True


@router.callback_query(F.data.startswith("tpl:m:"))
async def tpl_members(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The members editor."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await drop_input(state)
        (template_id,) = callback_ints(callback.data, "tpl:m:", 1)
        await safe_callback_answer(callback)
        await _show_members(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _show_member(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, actor: int,
                       template_id: int, index: int) -> None:
    row = await svc.template(actor, template_id)
    tpl = row.template
    index = _member_index(tpl, index)
    member = tpl.members[index]
    custom = list(await svc.placeholders())
    text = "\n".join([
        t("tpl_member_title", n=index + 1, member=h(member_title(member.member)), route=h(kb.route_label(member.route))),
        "",
        _member_line(index + 1, tpl, member),
        "",
        placeholders_help(custom),
    ])
    removable = len(tpl.members) > 1 or not (tpl.is_default or row.subscriptions)
    await safe_edit_message_text(message, text, reply_markup=kb.member_keyboard(tpl, index, removable=removable))


@router.callback_query(F.data.startswith("tpl:mi:"))
async def tpl_member(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """One member: its key and servers, move, name, remove."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await drop_input(state)
        template_id, index = callback_ints(callback.data, "tpl:mi:", 2)
        await safe_callback_answer(callback)
        await _show_member(callback.message, svc, callback.from_user.id, template_id, index)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:m[udcx]:\d{1,9}:\d{1,3}(:[0-9a-f]{8})?$"))
async def tpl_member_change(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Up (u), down (d), back to the style's name (c), remove (x)."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, verb, raw_id, raw_index, *mark = callback.data.split(":")
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        index = _same_list(tpl, int(raw_index), "".join(mark))
        members = list(tpl.members)
        target = index
        if verb == "mu" and index > 0:
            members[index - 1], members[index] = members[index], members[index - 1]
            target = index - 1
        elif verb == "md" and index < len(members) - 1:
            members[index + 1], members[index] = members[index], members[index + 1]
            target = index + 1
        elif verb == "mc":
            members[index] = replace(members[index], name=None)
        elif verb == "mx":
            del members[index]
        if not await _save(callback, state, svc, tpl, members=members):
            return
        await safe_callback_answer(callback, t("tpl_saved"))
        if verb == "mx":
            await _show_members(callback.message, svc, callback.from_user.id, tpl.id)
        else:
            await _show_member(callback.message, svc, callback.from_user.id, tpl.id, target)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:ma:\d{1,9}$"))
async def tpl_member_add(callback: CallbackQuery, services: Services) -> None:
    """Add a member, step 1: the protocol member."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:ma:", 1)
        tpl = (await svc.template(callback.from_user.id, template_id)).template
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_member_add_ask"),
                                     reply_markup=kb.member_keys_keyboard(f"tpl:ma:{tpl.id}", f"tpl:m:{tpl.id}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^tpl:ma:\d{{1,9}}:{kb.MEMBER_WORD}$"))
async def tpl_member_add_route(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Add a member, step 2: its servers."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, word = callback.data.split(":")
        member = _member_type(word)
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, t("tpl_member_route_ask", member=h(member_title(member))),
            reply_markup=kb.member_servers_keyboard(f"tpl:mr:{tpl.id}:{word}", f"tpl:ma:{tpl.id}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _member_type(word: str) -> str:
    """The key type of a button of kb.member_keys_keyboard; one of the admin's own may be gone."""
    member = kb.member_of_button(word)
    if member is None:
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return member


async def _add_member(
    callback: CallbackQuery, state: FSMContext | None, svc: KeyTemplateService, tpl: BundleTemplate, member: str, route: str,
) -> None:
    """The member at the end, its name the style's until one is set; then the list."""
    if callback.from_user is None or not await _save(
            callback, state, svc, tpl, members=[*tpl.members, TemplateMember(member, route, None)]):
        return
    await safe_callback_answer(callback, t("tpl_saved"))
    await _show_members(callback.message, svc, callback.from_user.id, tpl.id)


@router.callback_query(F.data.regexp(rf"^tpl:mr:\d{{1,9}}:{kb.MEMBER_WORD}:[sdaiec]$"))
async def tpl_member_add_done(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The servers of the new member: a group of them adds it, «Выбрать…» opens the list."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, raw_member, letter = callback.data.split(":")
        member = _member_type(raw_member)
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        if letter == kb.ROUTE_CHOOSE:
            await _pick_servers(callback, state, services, tpl, member, None, f"tpl:ma:{tpl.id}:{raw_member}")
        else:
            await _add_member(callback, state, svc, tpl, member, dict(kb.ROUTE_CHOICES)[letter])
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^tpl:mk:\d{{1,9}}:\d{{1,3}}:[0-9a-f]{{8}}(:{kb.MEMBER_WORD})?$"))
async def tpl_member_key(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """«🔑 Сменить ключ»: the key types, then this one in its place — its servers and name stay."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, raw_index, mark, *chosen = callback.data.split(":")
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        index = _same_list(tpl, int(raw_index), mark)
        now = tpl.members[index]
        if not chosen:
            await safe_callback_answer(callback)
            await safe_edit_message_text(
                callback.message,
                t("tpl_member_key_ask", n=index + 1, member=h(member_title(now.member)), route=h(kb.route_label(now.route))),
                reply_markup=kb.member_keys_keyboard(callback.data, f"tpl:mi:{tpl.id}:{index}"))
            return
        await _replace_member(callback, state, svc, tpl, index, replace(now, member=_member_type(chosen[0])))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:ms:\d{1,9}:\d{1,3}:[0-9a-f]{8}(:[sdaiec])?$"))
async def tpl_member_servers(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """«🖥 Сменить серверы»: the groups of servers, then this one — or «Выбрать…», the list."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, raw_index, mark, *letter = callback.data.split(":")
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        index = _same_list(tpl, int(raw_index), mark)
        now = tpl.members[index]
        if not letter:
            await safe_callback_answer(callback)
            await safe_edit_message_text(
                callback.message, t("tpl_member_route_ask", member=h(member_title(now.member))),
                reply_markup=kb.member_servers_keyboard(callback.data, f"tpl:mi:{tpl.id}:{index}", now.route))
        elif letter[0] == kb.ROUTE_CHOOSE:
            await _pick_servers(callback, state, services, tpl, now.member, index, f"tpl:ms:{raw_id}:{raw_index}:{mark}")
        else:
            await _replace_member(callback, state, svc, tpl, index, replace(now, route=dict(kb.ROUTE_CHOICES)[letter[0]]))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _replace_member(
    callback: CallbackQuery, state: FSMContext | None, svc: KeyTemplateService, tpl: BundleTemplate, index: int,
    member: TemplateMember,
) -> None:
    """*member* in the place of the number *index*; then its screen. Its name is checked by the save."""
    members = [*tpl.members[:index], member, *tpl.members[index + 1:]]
    if callback.from_user is None or not await _save(callback, state, svc, tpl, members=members):
        return
    await safe_callback_answer(callback, t("tpl_saved"))
    await _show_member(callback.message, svc, callback.from_user.id, tpl.id, index)


# «Выбрать…»: what is ticked lives in the FSM data — a list of relays does not fit a button.


async def _pick_servers(
    callback: CallbackQuery, state: FSMContext | None, services: Services, tpl: BundleTemplate, member: str,
    index: int | None, back: str,
) -> None:
    """Open the list: main and every relay, the servers the member is on now ticked (main for a
    new one)."""
    if state is None:
        raise InvalidOperation("no dialog", key="tpl_err_moved")
    snapshot = services.relays.snapshot
    route = tpl.members[index].route if index is not None else ROUTE_DIRECT
    known = [relay.name for relay in snapshot.relays]
    # A named relay stays ticked while it is off; a group is what subscriptions get through it now.
    names = known if named_servers(route) is not None else [relay.name for relay in snapshot.for_subscriptions]
    pick = {
        "mark": secrets.token_hex(4), "id": tpl.id, "index": index, "member": member, "back": back,
        "list": members_mark(tpl.members), "chosen": list(route_servers(route, names, snapshot.locations)) or [None]}
    await state.update_data(**{_PICK: pick})
    await safe_callback_answer(callback)
    await _show_servers(callback, services, pick)


async def _show_servers(callback: CallbackQuery, services: Services, pick: dict[str, Any]) -> None:
    snapshot = services.relays.snapshot
    served = {relay.name for relay in snapshot.for_subscriptions}
    await safe_edit_message_text(
        callback.message, t("tpl_servers_ask", member=h(member_title(str(pick["member"])))),
        reply_markup=kb.servers_pick_keyboard(
            str(pick["mark"]), [(relay.name, relay.name in served) for relay in snapshot.relays], pick["chosen"],
            str(pick["back"])))


@router.callback_query(F.data.regexp(r"^tpl:pk:[0-9a-f]{8}:(d|r:[a-z0-9][a-z0-9-]{0,31}|ok)$"))
async def tpl_servers_pick(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A tick of «Выбрать…», or its «✅ Готово»: the member gets these servers, or is added on them."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, mark, what, *name = callback.data.split(":")
        pick: Any = (await state.get_data()).get(_PICK)
        if not isinstance(pick, dict) or pick.get("mark") != mark:
            raise InvalidOperation("another list", key="tpl_err_moved")
        chosen: list[str | None] = list(pick["chosen"])
        if what != "ok":
            server = name[0] if name else None
            if server is not None and server not in {relay.name for relay in services.relays.snapshot.relays}:
                raise InvalidOperation("relay gone", key="tpl_err_route", params={"route": server})
            chosen = [relay for relay in chosen if relay != server] if server in chosen else [*chosen, server]
            if not chosen:
                raise InvalidOperation("no servers", key="tpl_err_no_servers")
            pick = {**pick, "chosen": chosen}
            await state.update_data(**{_PICK: pick})
            await safe_callback_answer(callback)
            await _show_servers(callback, services, pick)
            return
        route = servers_route(chosen)
        tpl = (await svc.template(callback.from_user.id, int(pick["id"]))).template
        if pick["index"] is None:
            await _add_member(callback, state, svc, tpl, str(pick["member"]), route)
        else:
            index = _same_list(tpl, int(pick["index"]), str(pick["list"]))
            await _replace_member(callback, state, svc, tpl, index, replace(tpl.members[index], route=route))
        await state.update_data(**{_PICK: None})
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:mn:\d{1,9}:\d{1,3}(:[0-9a-f]{8})?$"))
async def tpl_member_name_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask for a member's name template."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, raw_index, *mark = callback.data.split(":")
        tpl = (await svc.template(callback.from_user.id, int(raw_id))).template
        index = _same_list(tpl, int(raw_index), "".join(mark))
        await state.set_state(KeyTemplateStates.member_name)
        await state.update_data(tpl_id=tpl.id, tpl_member=index, tpl_list=members_mark(tpl.members))
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, f"{t('tpl_member_name_ask')}\n\n{placeholders_help(list(await svc.placeholders()))}",
            reply_markup=kb.input_cancel_keyboard(f"tpl:mi:{tpl.id}:{index}"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTemplateStates.member_name)
async def tpl_member_name_input(message: Message, state: FSMContext, services: Services) -> None:
    """The typed name template: checked (placeholders, length, percent-encoding) on save."""
    try:
        svc = await enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        data = await state.get_data()
        template_id, index = int(data.get("tpl_id") or 0), int(data.get("tpl_member") or 0)
        back = kb.input_cancel_keyboard(f"tpl:mi:{template_id}:{index}")
        tpl = (await svc.template(message.from_user.id, template_id)).template
        try:
            _same_list(tpl, index, str(data.get("tpl_list") or ""))
        except InvalidOperation:
            await state.set_state(None)
            raise
        members = list(tpl.members)
        members[index] = replace(members[index], name=(message.text or "")[:_INPUT_MAX])
        try:
            await svc.update(message.from_user.id, tpl.id, members=members)
        except NeedsConfirmation as exc:
            await state.set_state(None)
            await state.update_data(**{_PENDING: _pending(tpl, members=members)})
            await message.answer(t("tpl_confirm_names", count=exc.count),
                                 reply_markup=kb.template_confirm_names_keyboard(tpl.id))
            return
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}", reply_markup=back)
            return
        await state.set_state(None)
        await message.answer(t("tpl_saved"), reply_markup=kb.template_back_keyboard(tpl.id))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.startswith("tpl:cf:"))
async def tpl_confirm_names(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«Сохранить» of a change that renames or reorders the keys of subscriptions in use: they
    show it at their next fetch. Nothing else in the subscriptions changes."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:cf:", 1)
        pending: Any = (await state.get_data()).get(_PENDING)
        if not isinstance(pending, dict) or pending.get("id") != template_id:
            raise InvalidOperation("nothing to confirm", key="tpl_nothing_pending")
        members = parse_members(str(pending["members"])) if pending.get("members") else None
        await svc.update(callback.from_user.id, template_id, members=members, order=pending.get("order"), confirmed=True,
                         expected=pending.get("expected"))
        await state.update_data(**{_PENDING: None})
        await safe_callback_answer(callback, t("tpl_saved"))
        await show_card(callback.message, svc, callback.from_user.id, template_id, t("tpl_names_saved"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── apply to existing / move ─────────────────────────────────────────────────


async def _plan(callback: CallbackQuery, svc: KeyTemplateService, template_id: int, target_id: int | None,
                *, delete: bool = False) -> None:
    if callback.from_user is None:
        return
    if runner.running:
        await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
        return
    title = await _run_title(svc, callback.from_user.id, template_id, target_id, delete=delete)
    await safe_callback_answer(callback)
    try:
        async with planning(callback.message, h(title)) as on_progress:
            summary = await svc.plan_apply(callback.from_user.id, template_id, target_id=target_id, on_progress=on_progress)
    except Exception as exc:
        logger.warning("Template apply dry run failed", exc_info=True)
        await safe_edit_message_text(callback.message, t("aio_failed", title=h(title), error=h(service_error_text(exc))),
                                     reply_markup=kb.template_back_keyboard(template_id))
        return
    if delete and not summary.results:  # its subscriptions are gone since the button was drawn
        await _show_delete(callback.message, svc, callback.from_user.id, template_id)
        return
    has_changes = bool(summary.with_outcome(ReconcileOutcome.PLANNED))
    await safe_edit_message_text(
        callback.message, plan_text(title, summary),
        reply_markup=kb.apply_confirm_keyboard(template_id, target_id, delete=delete) if has_changes
        else kb.template_back_keyboard(template_id),
    )


async def _run_title(svc: KeyTemplateService, actor: int, template_id: int, target_id: int | None, *,
                     delete: bool = False) -> str:
    source = (await svc.template(actor, template_id)).template
    if target_id is None:
        return t("tpl_apply_title", name=template_title(source))
    target = (await svc.template(actor, target_id)).template
    return t("tpl_delete_title" if delete else "tpl_move_title", name=template_title(source), target=template_title(target))


@router.callback_query(F.data.startswith("tpl:ap:"))
async def tpl_apply_plan(callback: CallbackQuery, services: Services) -> None:
    """«Применить к существующим (N)»: the dry-run plan (nothing written)."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:ap:", 1)
        await _plan(callback, svc, template_id, None)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:mv:\d{1,9}$"))
async def tpl_move_targets(callback: CallbackQuery, services: Services) -> None:
    """«Перенести подписки»: to which template."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = callback_ints(callback.data, "tpl:mv:", 1)
        targets = [row.template for row in await svc.templates(callback.from_user.id)
                   if row.template.id != template_id and row.template.members]
        if not targets:
            raise InvalidOperation("no template to move to", key="tpl_err_no_target")
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_move_ask"),
                                     reply_markup=kb.targets_keyboard(template_id, targets, "tpl:mvp"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:mvp:") | F.data.startswith("tpl:dmp:"))
async def tpl_move_plan(callback: CallbackQuery, services: Services) -> None:
    """The plan of a move — or of a move and the delete (``dmp``). Nothing written."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.data is None:
            return
        prefix = callback.data[: len("tpl:mvp:")]
        template_id, target_id = callback_ints(callback.data, prefix, 2)
        if template_id == target_id:
            raise InvalidCallbackData(t("invalid_callback_btn"))
        await _plan(callback, svc, template_id, target_id, delete=prefix == "tpl:dmp:")
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:apr:") | F.data.startswith("tpl:mvr:") | F.data.startswith("tpl:dmr:"))
async def tpl_apply_run(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Run the confirmed apply / move / move and delete in the background. Dangerous (TOTP): it
    creates and revokes keys in every subscription of the template."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None or callback.message is None:
            return
        prefix = callback.data[: len("tpl:apr:")]
        target_id: int | None = None
        if prefix == "tpl:apr:":
            (template_id,) = callback_ints(callback.data, prefix, 1)
        else:
            template_id, target_id = callback_ints(callback.data, prefix, 2)
            if template_id == target_id:
                raise InvalidCallbackData(t("invalid_callback_btn"))
        delete = prefix == "tpl:dmr:"
        title = await _run_title(svc, callback.from_user.id, template_id, target_id, delete=delete)
        if not await require_totp(callback, state, services, action="key_templates_apply"):
            return
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    # The check and the start have no await between them: a double tap starts one run.
    if runner.running:
        await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
        return
    runner.start(run_apply(services, svc, StoredMessage(callback.message), callback.from_user.id, template_id, target_id,
                           title, delete=delete))
    await safe_callback_answer(callback, t("aio_started"))


async def run_apply(
    services: Services,
    svc: KeyTemplateService,
    screen: StoredMessage,
    actor_user_id: int,
    template_id: int,
    target_id: int | None,
    title: str,
    *,
    delete: bool = False,
    timer: Timer | None = None,
) -> None:
    """The background run (bot/handlers/admin_bundles.run_bulk). Never raises."""

    async def work(progress: ProgressReporter) -> ReconcileSummary:
        return await svc.apply(actor_user_id, template_id, target_id=target_id, on_progress=progress,
                               should_stop=runner.stop_requested, delete=delete)

    async def result(summary: ReconcileSummary) -> tuple[str, InlineKeyboardMarkup]:
        text = reconcile_report_text(h(title), summary)
        if not delete:
            return text, kb.template_back_keyboard(template_id)
        if await svc.gone(actor_user_id, template_id):
            return f"{text}\n\n{t('tpl_deleted_after_move')}", kb.menu_back_keyboard()
        return f"{text}\n\n{t('tpl_not_deleted')}", kb.template_back_keyboard(template_id)

    await run_bulk(services, screen, actor_user_id,
                   {"what": "apply", "template": template_id, "target": target_id, "delete": delete},
                   title, work, result, kb.template_back_keyboard(template_id), timer=timer)


async def resume_bulk_run(bot: Any, services: Services, op: TrackedOp) -> None:
    """After a restart of the bot: the bulk run it was in the middle of goes on in its message
    (services/tracked_ops.py). What is done already is not done twice: each subscription is
    looked at again, and one in shape is left alone."""
    svc = services.key_templates
    screen = StoredMessage(bot=bot, chat_id=op.chat_id if op.chat_id is not None else op.initiator, message_id=op.message_id)
    with use_locale(await recipient_locale(services, op.initiator)):
        if op.data.get("what") == "sync":
            run = run_reconcile(services, screen, op.initiator)
        elif op.data.get("what") == "apply" and svc is not None:
            try:
                template_id, delete = int(op.data["template"]), bool(op.data.get("delete"))
                target_id = int(op.data["target"]) if op.data.get("target") is not None else None
                if delete and await svc.gone(op.initiator, template_id):  # stopped after the last step
                    await drop_run(services)
                    await screen.edit(None, t("tpl_deleted_after_move"), reply_markup=kb.menu_back_keyboard())
                    return
                title = await _run_title(svc, op.initiator, template_id, target_id, delete=delete)
            except (KeyError, TypeError, ValueError, ServiceError) as exc:
                logger.warning("the bulk run cannot go on after the restart: %s", type(exc).__name__)
                await drop_run(services)
                error = service_error_text(exc) if isinstance(exc, ServiceError) else t("tpl_err_missing")
                await screen.edit(None, t("aio_failed", title=t("tpl_run_title"), error=h(error)),
                                  reply_markup=kb.menu_back_keyboard())
                return
            run = run_apply(services, svc, screen, op.initiator, template_id, target_id, title, delete=delete)
        elif op.data.get("what") in SERVER_RUNS:
            try:
                run = resume_server_run(bot, services, screen, op)
            except ValueError as exc:
                logger.warning("the bulk run cannot go on after the restart: %s", exc)
                await drop_run(services)
                return
        else:
            await drop_run(services)
            return
        if runner.running:  # started by hand in the meantime: that one is the stored run now
            run.close()
            return
        runner.start(run)


def install_bulk_resumer(bot: Any, services: Services) -> None:
    """Register :func:`resume_bulk_run` with services.tracked_ops (bot/app.py)."""
    ops = getattr(services, "tracked_ops", None)
    if ops is None:
        return

    async def resume(op: TrackedOp) -> None:
        await resume_bulk_run(bot, services, op)

    ops.register(BULK_OP, resume)


# ── placeholders ─────────────────────────────────────────────────────────────


def placeholders_text(items: tuple[Placeholder, ...]) -> str:
    lines = [t("tpl_ph_title"), "", t("tpl_ph_intro"), ""]
    if not items:
        lines.append(t("tpl_ph_none"))
    for p in items:
        per = ", ".join(f"{h(server)}: {code(value)}" for server, value in sorted(p.per_server.items()))
        lines.append(f"• {code('{' + p.name + '}')} = {code(p.value) if p.value else t('tpl_preview_empty')}"
                     + (f" ({per})" if per else ""))
    return "\n".join(lines)


@router.callback_query(F.data == "tpl:ph")
async def tpl_placeholders(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The admin's placeholders."""
    try:
        svc = await enter(callback, services)
        if svc is None:
            return
        await drop_input(state)
        items = await svc.placeholders()
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, placeholders_text(items),
                                     reply_markup=kb.placeholders_keyboard(items))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "tpl:pha")
async def tpl_placeholder_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask for «имя = значение» (or «имя@сервер = значение»)."""
    try:
        svc = await enter(callback, services)
        if svc is None:
            return
        await state.set_state(KeyTemplateStates.placeholder)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_ph_ask"), reply_markup=kb.input_cancel_keyboard("tpl:ph"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTemplateStates.placeholder)
async def tpl_placeholder_input(message: Message, state: FSMContext, services: Services) -> None:
    """Save a placeholder; a server's own value keeps the default and the other servers'."""
    try:
        svc = await enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        match = _PH_INPUT_RE.match((message.text or "")[:_INPUT_MAX])
        try:
            if match is None:
                raise InvalidOperation("placeholder input", key="tpl_err_ph_input")
            name, server, value = match.group(1), match.group(2), match.group(3)
            old = next((p for p in await svc.placeholders() if p.name == name), Placeholder(name))
            if server is None:
                ph = Placeholder(name, value, dict(old.per_server))
            else:
                per = dict(old.per_server)
                if value:
                    per[server] = value
                else:
                    per.pop(server, None)
                ph = Placeholder(name, old.value, per)
            await svc.save_placeholder(message.from_user.id, ph)
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}",
                                 reply_markup=kb.input_cancel_keyboard("tpl:ph"))
            return
        await state.set_state(None)
        items = await svc.placeholders()
        await message.answer(placeholders_text(items), reply_markup=kb.placeholders_keyboard(items))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.startswith("tpl:phx:"))
async def tpl_placeholder_delete(callback: CallbackQuery, services: Services) -> None:
    """Delete a placeholder — refused while a name template uses it."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        name = callback.data.removeprefix("tpl:phx:")
        if not PLACEHOLDER_NAME_RE.match(name):
            raise InvalidCallbackData(t("invalid_callback_btn"))
        await svc.delete_placeholder(callback.from_user.id, name)
        items = await svc.placeholders()
        await safe_callback_answer(callback, t("tpl_deleted"))
        await safe_edit_message_text(callback.message, placeholders_text(items),
                                     reply_markup=kb.placeholders_keyboard(items))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── single keys ──────────────────────────────────────────────────────────────


def singles_text(singles: dict[str, SingleType]) -> str:
    lines = [t("tpl_sg_title"), "", t("tpl_sg_intro"), ""]
    for member in MEMBERS:
        single = singles.get(member)
        if single is None:
            continue
        name = code(single.name) if single.name else t("tpl_sg_name_today")
        lines.append(f"• {h(member_title(member))} — {t(f'tpl_vis_{single.visibility}')}; {name}")
    own = own_types().items
    if own:  # who may issue one and its name are the type's own: its card has them
        lines += ["", t("tpl_sg_own"), *(
            f"• {h(kt.name)} — {t(f'tpl_vis_{kt.visibility}')}; {code(kt.name_template) if kt.name_template else t('tpl_sg_name_today')}"
            for kt in own)]
    return "\n".join(lines)


def _single_index(data: str, prefix: str) -> int:
    (index,) = callback_ints(data, prefix, 1)
    if index >= len(MEMBERS):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return index


async def _show_single(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, index: int) -> None:
    single = (await svc.single_types())[MEMBERS[index]]
    name = code(single.name) if single.name else t("tpl_sg_name_today")
    text = "\n".join([
        t("tpl_sg_one", member=h(member_title(single.member)), who=t(f"tpl_vis_{single.visibility}"), name=name),
        "",
        placeholders_help(list(await svc.placeholders())),
        t("tpl_sg_no_n"),
    ])
    await safe_edit_message_text(message, text, reply_markup=kb.single_keyboard(index, single))


@router.callback_query(F.data == "tpl:sg")
async def tpl_singles(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The single key types: who may issue each, its name."""
    try:
        svc = await enter(callback, services)
        if svc is None:
            return
        await drop_input(state)
        singles = await svc.single_types()
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, singles_text(singles), reply_markup=kb.singles_keyboard(singles))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:sgm:"))
async def tpl_single(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.data is None:
            return
        await drop_input(state)
        index = _single_index(callback.data, "tpl:sgm:")
        await safe_callback_answer(callback)
        await _show_single(callback.message, svc, index)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:sgv:") | F.data.startswith("tpl:sgc:"))
async def tpl_single_change(callback: CallbackQuery, services: Services) -> None:
    """Who may issue it (v: every approved ⇄ the admins), or back to today's name (c)."""
    try:
        svc = await enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        verb = callback.data[: len("tpl:sgv:")]
        index = _single_index(callback.data, verb)
        single = (await svc.single_types())[MEMBERS[index]]
        if verb == "tpl:sgv:":
            other = next(v for v in VISIBILITIES if v != single.visibility)
            single = SingleType(single.member, other, single.name)
        else:
            single = SingleType(single.member, single.visibility, None)
        await svc.save_single(callback.from_user.id, single)
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_single(callback.message, svc, index)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:sgn:"))
async def tpl_single_name_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        svc = await enter(callback, services)
        if svc is None or callback.data is None:
            return
        index = _single_index(callback.data, "tpl:sgn:")
        await state.set_state(KeyTemplateStates.single_name)
        await state.update_data(tpl_single=index)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            f"{t('tpl_member_name_ask')}\n\n{placeholders_help(list(await svc.placeholders()))}\n{t('tpl_sg_no_n')}",
            reply_markup=kb.input_cancel_keyboard(f"tpl:sgm:{index}"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTemplateStates.single_name)
async def tpl_single_name_input(message: Message, state: FSMContext, services: Services) -> None:
    """The single key's name template: the next link of every such key shows it."""
    try:
        svc = await enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        index = int((await state.get_data()).get("tpl_single") or 0)
        if not 0 <= index < len(MEMBERS):
            await state.set_state(None)
            raise InvalidOperation("single type", key="tpl_err_missing")
        single = (await svc.single_types())[MEMBERS[index]]
        try:
            await svc.save_single(message.from_user.id,
                                  SingleType(single.member, single.visibility, (message.text or "")[:_INPUT_MAX]))
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}",
                                 reply_markup=kb.input_cancel_keyboard(f"tpl:sgm:{index}"))
            return
        await state.set_state(None)
        singles = await svc.single_types()
        await message.answer(singles_text(singles), reply_markup=kb.singles_keyboard(singles))
    except Exception as exc:
        await answer_message_error(message, exc)
