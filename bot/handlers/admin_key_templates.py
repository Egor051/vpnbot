"""«🧩 Шаблоны» — the admin's subscription templates, placeholders and single keys.

docs/key-templates.md. Opened from «🔗 All-in-One». The logic is
services/key_templates_admin.KeyTemplateService; here are the screens:

* the list, a template's card (its members and a preview of the names a sample key
  gets), new = a copy of the default, copy, rename / describe, who sees it, its
  style, the default, delete (refused for a built-in, the default, or one in use);
* the members editor: add (member, then route), up / down, a member's name template,
  back to the style's name, remove;
* «применить к существующим (N)» and «перенести подписки»: a dry-run plan first (what
  each subscription gets created / revoked), then «Выполнить» — dangerous (TOTP,
  ``key_templates_apply``), run in the background through the SAME runner as the
  All-in-One bulk runs (one at a time), with the same progress message and report;
* a change of the names of a template in use asks first: its subscriptions show
  the new names at their next fetch;
* the placeholders and the single key types (who may issue each, its name).

Superadmin only, and inert while ``SUBSCRIPTION_ENABLED`` is false; every handler
checks both itself, so a replayed callback is refused, not just hidden.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InaccessibleMessage, Message

from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.fsm.states import KeyTemplateStates
from bot.guards import require_superadmin
from bot.handlers.admin_bundles import (
    ProgressReporter,
    reconcile_issue_blocks,
    reconcile_plan_steps_text,
    reconcile_report_text,
    runner,
)
from bot.handlers.common import (
    InvalidCallbackData,
    answer_callback_error,
    answer_message_error,
    service_error_text,
)
from bot.keyboards import admin_key_templates as kb
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import Timer
from bot.totp_gate import require_totp
from i18n import t
from services.errors import InvalidOperation
from services.key_bundles import ReconcileOutcome, ReconcileResult, ReconcileSummary
from services.key_templates import (
    BUILTIN_PLACEHOLDERS,
    MEMBERS,
    PLACEHOLDER_NAME_RE,
    ROUTE_DIRECT,
    ROUTE_EXTERNAL,
    ROUTE_INTERNAL,
    ROUTE_RELAY_PREFIX,
    ROUTE_RELAYS,
    VISIBILITIES,
    BundleTemplate,
    Placeholder,
    TemplateMember,
    dump_members,
    parse_members,
)
from services.key_templates_admin import (
    KeyTemplateService,
    NeedsConfirmation,
    SingleType,
    TemplateRow,
    builtin_name_text,
)
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)

_PENDING = "tpl_pending"
_LIST_LIMIT = 15
_PREVIEW_LIMIT = 20
_INPUT_MAX = 400
_RELAY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
# «имя = значение» or «имя@сервер = значение» (сервер: main or a relay's name).
_PH_INPUT_RE = re.compile(r"^\s*([a-z][a-z0-9_]{0,23})(?:@([a-z0-9][a-z0-9-]{0,31}))?\s*=\s*(.*?)\s*$", re.DOTALL)


# ── guards and parsing ───────────────────────────────────────────────────────


async def _enter(callback: CallbackQuery, services: Services) -> KeyTemplateService | None:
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


async def _enter_message(message: Message, state: FSMContext, services: Services) -> KeyTemplateService | None:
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


def _ints(data: str, prefix: str, count: int) -> list[int]:
    """``<prefix>:<n>[:<n>…]`` → the *count* numbers; anything else is a bad button."""
    rest = data.removeprefix(prefix)
    parts = rest.split(":") if rest != data else []
    if len(parts) != count or not all(p.isdigit() and len(p) <= 9 for p in parts):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return [int(p) for p in parts]


async def _drop_input(state: FSMContext | None) -> None:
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


def _editable(template: BundleTemplate) -> BundleTemplate:
    if template.builtin:
        raise InvalidOperation("a built-in template", key="tpl_err_builtin")
    return template


# ── text ─────────────────────────────────────────────────────────────────────


def _template_title(template: BundleTemplate) -> str:
    return t(f"bundle_kind_{template.kind}") if template.builtin else template.name


def menu_text(rows: list[TemplateRow]) -> str:
    lines = [t("tpl_menu_title"), "", t("tpl_menu_intro"), ""]
    for row in rows:
        tpl = row.template
        marks = ("⭐ " if tpl.is_default else "") + ("🔒 " if tpl.builtin else "")
        lines.append(t("tpl_menu_row", marks=marks, name=h(_template_title(tpl)),
                       who=t(f"tpl_vis_{tpl.visibility}"), count=row.subscriptions))
    return "\n".join(lines)


def _member_line(i: int, template: BundleTemplate, member: TemplateMember) -> str:
    name = code(member.name) if member.name is not None else t("tpl_name_style", text=code(
        builtin_name_text(template.kind, member.member)))
    return f"{i}. {h(kb.member_label(member.member))} · {h(kb.route_label(member.route))} — {name}"


def card_text(row: TemplateRow, preview: list[tuple[str, str]]) -> str:
    tpl = row.template
    lines = [t("tpl_card_title", name=h(_template_title(tpl)))]
    if tpl.builtin:
        lines.append(t("tpl_card_builtin"))
    if tpl.description:
        lines.append(h(tpl.description))
    lines += [
        "",
        t("tpl_card_fields", kind=t(f"bundle_kind_{tpl.kind}"), who=t(f"tpl_vis_{tpl.visibility}"),
          default=t("tpl_yes") if tpl.is_default else t("tpl_no"), count=row.subscriptions),
        "",
        t("tpl_card_members"),
        *[_member_line(i, tpl, m) for i, m in enumerate(tpl.members, start=1)],
        "",
        t("tpl_card_preview"),
        *[f"• {h(slot)}: {code(name) if name else t('tpl_preview_empty')}" for slot, name in preview[:_PREVIEW_LIMIT]],
    ]
    if len(preview) > _PREVIEW_LIMIT:
        lines.append(t("aio_list_more", count=len(preview) - _PREVIEW_LIMIT))
    if row.subscriptions:
        lines += ["", t("tpl_card_in_use", count=row.subscriptions)]
    return "\n".join(lines)


def _placeholders_help(custom: list[Placeholder]) -> str:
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
    created = ", ".join(f"+{name}" for name in result.to_create)
    deleted = ", ".join(f"−{name}" for name in result.to_delete)
    change = "; ".join(part for part in (created, deleted) if part) or t("tpl_plan_only_template")
    return f"• {h(t('bundle_title', id=result.display_no))}: {h(change)}"


# ── the list and a template ──────────────────────────────────────────────────


@router.callback_query(F.data == "tpl:menu")
async def tpl_menu(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The templates, the placeholders and the single keys."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        await _drop_input(state)
        rows = await svc.templates(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, menu_text(rows), reply_markup=kb.templates_menu_keyboard(rows))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _show_card(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, actor: int,
                     template_id: int, prefix: str = "") -> None:
    row = await svc.template(actor, template_id)
    text = card_text(row, await svc.preview(row.template))
    await safe_edit_message_text(message, f"{prefix}\n\n{text}" if prefix else text,
                                 reply_markup=kb.template_card_keyboard(row))


@router.callback_query(F.data.startswith("tpl:t:"))
async def tpl_card(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """A template's card: fields, members, the preview of the names."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await _drop_input(state)
        (template_id,) = _ints(callback.data, "tpl:t:", 1)
        await safe_callback_answer(callback)
        await _show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "tpl:new")
async def tpl_new(callback: CallbackQuery, services: Services) -> None:
    """A new template: a copy of the default, to edit."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None:
            return
        default = next((row.template for row in await svc.templates(callback.from_user.id) if row.template.is_default),
                       None)
        if default is None:
            raise InvalidOperation("no default template", key="tpl_err_missing")
        made = await svc.copy(callback.from_user.id, default.id)
        await safe_callback_answer(callback, t("tpl_created"))
        await _show_card(callback.message, svc, callback.from_user.id, made.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:copy:"))
async def tpl_copy(callback: CallbackQuery, services: Services) -> None:
    """A copy of this template (a built-in's names written out as templates)."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:copy:", 1)
        made = await svc.copy(callback.from_user.id, template_id)
        await safe_callback_answer(callback, t("tpl_created"))
        await _show_card(callback.message, svc, callback.from_user.id, made.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:vis:"))
async def tpl_visibility(callback: CallbackQuery, services: Services) -> None:
    """Who sees the template in «Создать ключ»: every approved user ⇄ the admins."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:vis:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        other = next(v for v in VISIBILITIES if v != row.template.visibility)
        await svc.update(callback.from_user.id, template_id, visibility=other)
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:kind:"))
async def tpl_kind(callback: CallbackQuery, services: Services) -> None:
    """The template's style (basic ⇄ extended): the names by default and the kind its
    NEW subscriptions get; existing ones change kind only through «применить»."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:kind:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        tpl = _editable(row.template)
        await svc.update(callback.from_user.id, template_id, kind="basic" if tpl.kind == "extended" else "extended")
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:def:"))
async def tpl_default(callback: CallbackQuery, services: Services) -> None:
    """The default: what «Создать ключ» offers first."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:def:", 1)
        await svc.set_default(callback.from_user.id, template_id)
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_card(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:del:"))
async def tpl_delete_ask(callback: CallbackQuery, services: Services) -> None:
    """The confirmation of a delete."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:del:", 1)
        row = await svc.template(callback.from_user.id, template_id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_delete_ask", name=h(row.template.name)),
                                     reply_markup=kb.template_delete_keyboard(template_id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:delok:"))
async def tpl_delete(callback: CallbackQuery, services: Services) -> None:
    """Delete — refused for a built-in, the default, or a template with subscriptions."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:delok:", 1)
        await svc.delete(callback.from_user.id, template_id)
        rows = await svc.templates(callback.from_user.id)
        await safe_callback_answer(callback, t("tpl_deleted"))
        await safe_edit_message_text(callback.message, menu_text(rows), reply_markup=kb.templates_menu_keyboard(rows))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── typed name / description ─────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^tpl:ed:\d{1,9}:[nd]$"))
async def tpl_edit_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask for the new name (n) or description (d)."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, field = callback.data.split(":")
        row = await svc.template(callback.from_user.id, int(raw_id))
        if field == "n":
            _editable(row.template)
        await state.set_state(KeyTemplateStates.name if field == "n" else KeyTemplateStates.description)
        await state.update_data(tpl_id=row.template.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_name_ask" if field == "n" else "tpl_desc_ask"),
                                     reply_markup=kb.input_cancel_keyboard(f"tpl:t:{row.template.id}"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTemplateStates.name)
async def tpl_name_input(message: Message, state: FSMContext, services: Services) -> None:
    await _field_input(message, state, services, "name")


@router.message(KeyTemplateStates.description)
async def tpl_desc_input(message: Message, state: FSMContext, services: Services) -> None:
    await _field_input(message, state, services, "description")


async def _field_input(message: Message, state: FSMContext, services: Services, field: str) -> None:
    try:
        svc = await _enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        template_id = int((await state.get_data()).get("tpl_id") or 0)
        text = (message.text or "")[:_INPUT_MAX]
        try:
            if field == "name":
                await svc.update(message.from_user.id, template_id, name=text)
            else:
                await svc.update(message.from_user.id, template_id, description="" if text.strip() == "-" else text)
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('tpl_try_again')}",
                                 reply_markup=kb.input_cancel_keyboard(f"tpl:t:{template_id}"))
            return
        await state.set_state(None)
        row = await svc.template(message.from_user.id, template_id)
        await message.answer(card_text(row, await svc.preview(row.template)), reply_markup=kb.template_card_keyboard(row))
    except Exception as exc:
        await answer_message_error(message, exc)


# ── members ──────────────────────────────────────────────────────────────────


async def _show_members(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, actor: int,
                        template_id: int, prefix: str = "") -> None:
    tpl = _editable((await svc.template(actor, template_id)).template)
    lines = [t("tpl_members_title", name=h(tpl.name)), "",
             *[_member_line(i, tpl, m) for i, m in enumerate(tpl.members, start=1)], "", t("tpl_members_hint")]
    text = "\n".join(lines)
    await safe_edit_message_text(message, f"{prefix}\n\n{text}" if prefix else text,
                                 reply_markup=kb.members_keyboard(tpl))


async def _save_members(
    callback: CallbackQuery, state: FSMContext | None, svc: KeyTemplateService, template: BundleTemplate,
    members: list[TemplateMember], *, back: str,
) -> bool:
    """Save *members*; True: saved. A rename of a template in use asks first — the
    change waits in the FSM data for «Сохранить» (``tpl:cf``)."""
    if callback.from_user is None:
        return False
    try:
        await svc.update(callback.from_user.id, template.id, members=members)
    except NeedsConfirmation as exc:
        if state is None:
            raise
        await state.update_data(**{_PENDING: {"id": template.id, "members": dump_members(members), "back": back}})
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_confirm_names", count=exc.count),
                                     reply_markup=kb.template_confirm_names_keyboard(template.id))
        return False
    return True


@router.callback_query(F.data.startswith("tpl:m:"))
async def tpl_members(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The members editor."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await _drop_input(state)
        (template_id,) = _ints(callback.data, "tpl:m:", 1)
        await safe_callback_answer(callback)
        await _show_members(callback.message, svc, callback.from_user.id, template_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _show_member(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, actor: int,
                       template_id: int, index: int) -> None:
    tpl = _editable((await svc.template(actor, template_id)).template)
    index = _member_index(tpl, index)
    member = tpl.members[index]
    custom = list(await svc.placeholders())
    text = "\n".join([
        t("tpl_member_title", n=index + 1, member=h(kb.member_label(member.member)), route=h(kb.route_label(member.route))),
        "",
        _member_line(index + 1, tpl, member),
        "",
        _placeholders_help(custom),
    ])
    await safe_edit_message_text(message, text, reply_markup=kb.member_keyboard(tpl, index))


@router.callback_query(F.data.startswith("tpl:mi:"))
async def tpl_member(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """One member: move, name, remove."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        await _drop_input(state)
        template_id, index = _ints(callback.data, "tpl:mi:", 2)
        await safe_callback_answer(callback)
        await _show_member(callback.message, svc, callback.from_user.id, template_id, index)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:m[udcx]:\d{1,9}:\d{1,3}$"))
async def tpl_member_change(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Up (u), down (d), back to the style's name (c), remove (x)."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, verb, raw_id, raw_index = callback.data.split(":")
        tpl = _editable((await svc.template(callback.from_user.id, int(raw_id))).template)
        index = _member_index(tpl, int(raw_index))
        members = list(tpl.members)
        target = index
        if verb == "mu" and index > 0:
            members[index - 1], members[index] = members[index], members[index - 1]
            target = index - 1
        elif verb == "md" and index < len(members) - 1:
            members[index + 1], members[index] = members[index], members[index + 1]
            target = index + 1
        elif verb == "mc":
            members[index] = TemplateMember(members[index].member, members[index].route, None)
        elif verb == "mx":
            del members[index]
        if not await _save_members(callback, state, svc, tpl, members, back=f"tpl:m:{tpl.id}"):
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
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:ma:", 1)
        tpl = _editable((await svc.template(callback.from_user.id, template_id)).template)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_member_add_ask"),
                                     reply_markup=kb.member_add_keyboard(tpl.id))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:ma:\d{1,9}:\d{1,2}$"))
async def tpl_member_add_route(callback: CallbackQuery, services: Services) -> None:
    """Add a member, step 2: the route."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        template_id, member_index = _ints(callback.data, "tpl:ma:", 2)
        if member_index >= len(MEMBERS):
            raise InvalidCallbackData(t("invalid_callback_btn"))
        tpl = _editable((await svc.template(callback.from_user.id, template_id)).template)
        relays = [relay.name for relay in services.relays.snapshot.relays]
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, t("tpl_member_route_ask", member=h(kb.member_label(MEMBERS[member_index]))),
            reply_markup=kb.member_route_keyboard(tpl.id, member_index, relays),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:mr:\d{1,9}:\d{1,2}:(d|a|i|e|r:[a-z0-9][a-z0-9-]{0,31})$"))
async def tpl_member_add_done(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Add the member at the end (its name: the style's until one is set)."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        _, _, raw_id, raw_member, *route_parts = callback.data.split(":")
        member_index = int(raw_member)
        if member_index >= len(MEMBERS):
            raise InvalidCallbackData(t("invalid_callback_btn"))
        fixed = {"d": ROUTE_DIRECT, "a": ROUTE_RELAYS, "i": ROUTE_INTERNAL, "e": ROUTE_EXTERNAL}
        if route_parts[0] in fixed:
            route = fixed[route_parts[0]]
        else:
            name = route_parts[1]
            if not _RELAY_RE.match(name) or name not in {r.name for r in services.relays.snapshot.relays}:
                raise InvalidCallbackData(t("invalid_callback_btn"))
            route = ROUTE_RELAY_PREFIX + name
        tpl = _editable((await svc.template(callback.from_user.id, int(raw_id))).template)
        members = [*tpl.members, TemplateMember(MEMBERS[member_index], route, None)]
        if not await _save_members(callback, state, svc, tpl, members, back=f"tpl:m:{tpl.id}"):
            return
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_members(callback.message, svc, callback.from_user.id, tpl.id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:mn:\d{1,9}:\d{1,3}$"))
async def tpl_member_name_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask for a member's name template."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        template_id, index = _ints(callback.data, "tpl:mn:", 2)
        tpl = _editable((await svc.template(callback.from_user.id, template_id)).template)
        index = _member_index(tpl, index)
        await state.set_state(KeyTemplateStates.member_name)
        await state.update_data(tpl_id=tpl.id, tpl_member=index)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, f"{t('tpl_member_name_ask')}\n\n{_placeholders_help(list(await svc.placeholders()))}",
            reply_markup=kb.input_cancel_keyboard(f"tpl:mi:{tpl.id}:{index}"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTemplateStates.member_name)
async def tpl_member_name_input(message: Message, state: FSMContext, services: Services) -> None:
    """The typed name template: checked (placeholders, length, percent-encoding) on save."""
    try:
        svc = await _enter_message(message, state, services)
        if svc is None or message.from_user is None:
            return
        data = await state.get_data()
        template_id, index = int(data.get("tpl_id") or 0), int(data.get("tpl_member") or 0)
        back = kb.input_cancel_keyboard(f"tpl:mi:{template_id}:{index}")
        tpl = _editable((await svc.template(message.from_user.id, template_id)).template)
        if not 0 <= index < len(tpl.members):
            await state.set_state(None)
            raise InvalidOperation("member gone", key="tpl_err_missing")
        members = list(tpl.members)
        members[index] = TemplateMember(members[index].member, members[index].route, (message.text or "")[:_INPUT_MAX])
        try:
            await svc.update(message.from_user.id, tpl.id, members=members)
        except NeedsConfirmation as exc:
            await state.set_state(None)
            await state.update_data(**{_PENDING: {"id": tpl.id, "members": dump_members(members),
                                                  "back": f"tpl:mi:{tpl.id}:{index}"}})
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
    """«Сохранить» of a change that renames the keys of subscriptions in use: they show
    the new names at their next fetch. Nothing else in the subscriptions changes."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:cf:", 1)
        pending: Any = (await state.get_data()).get(_PENDING)
        if not isinstance(pending, dict) or pending.get("id") != template_id:
            raise InvalidOperation("nothing to confirm", key="tpl_nothing_pending")
        members = parse_members(str(pending.get("members") or ""))
        await svc.update(callback.from_user.id, template_id, members=members, confirmed=True)
        await state.update_data(**{_PENDING: None})
        await safe_callback_answer(callback, t("tpl_saved"))
        await _show_card(callback.message, svc, callback.from_user.id, template_id, t("tpl_names_saved"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── apply to existing / move ─────────────────────────────────────────────────


async def _plan(callback: CallbackQuery, svc: KeyTemplateService, template_id: int, target_id: int | None) -> None:
    if callback.from_user is None:
        return
    if runner.running:
        await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
        return
    await safe_callback_answer(callback, t("aio_planning"))
    title = await _run_title(svc, callback.from_user.id, template_id, target_id)
    try:
        summary = await svc.plan_apply(callback.from_user.id, template_id, target_id=target_id)
    except Exception as exc:
        logger.warning("Template apply dry run failed", exc_info=True)
        await safe_edit_message_text(callback.message, t("aio_failed", title=h(title), error=h(service_error_text(exc))),
                                     reply_markup=kb.template_back_keyboard(template_id))
        return
    has_changes = bool(summary.with_outcome(ReconcileOutcome.PLANNED))
    await safe_edit_message_text(
        callback.message, plan_text(title, summary),
        reply_markup=kb.apply_confirm_keyboard(template_id, target_id) if has_changes
        else kb.template_back_keyboard(template_id),
    )


async def _run_title(svc: KeyTemplateService, actor: int, template_id: int, target_id: int | None) -> str:
    source = (await svc.template(actor, template_id)).template
    if target_id is None:
        return t("tpl_apply_title", name=_template_title(source))
    target = (await svc.template(actor, target_id)).template
    return t("tpl_move_title", name=_template_title(source), target=_template_title(target))


@router.callback_query(F.data.startswith("tpl:ap:"))
async def tpl_apply_plan(callback: CallbackQuery, services: Services) -> None:
    """«Применить к существующим (N)»: the dry-run plan (nothing written)."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:ap:", 1)
        await _plan(callback, svc, template_id, None)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^tpl:mv:\d{1,9}$"))
async def tpl_move_targets(callback: CallbackQuery, services: Services) -> None:
    """«Перенести подписки»: to which template."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        (template_id,) = _ints(callback.data, "tpl:mv:", 1)
        targets = [row.template for row in await svc.templates(callback.from_user.id) if row.template.id != template_id]
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("tpl_move_ask"),
                                     reply_markup=kb.move_targets_keyboard(template_id, targets))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:mvp:"))
async def tpl_move_plan(callback: CallbackQuery, services: Services) -> None:
    """The plan of a move (nothing written)."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.data is None:
            return
        template_id, target_id = _ints(callback.data, "tpl:mvp:", 2)
        if template_id == target_id:
            raise InvalidCallbackData(t("invalid_callback_btn"))
        await _plan(callback, svc, template_id, target_id)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:apr:") | F.data.startswith("tpl:mvr:"))
async def tpl_apply_run(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Run the confirmed apply / move in the background. Dangerous (TOTP): it creates
    and revokes keys in every subscription of the template."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None or callback.message is None:
            return
        if callback.data.startswith("tpl:apr:"):
            (template_id,) = _ints(callback.data, "tpl:apr:", 1)
            target_id: int | None = None
        else:
            template_id, target_id = _ints(callback.data, "tpl:mvr:", 2)
            if template_id == target_id:
                raise InvalidCallbackData(t("invalid_callback_btn"))
        title = await _run_title(svc, callback.from_user.id, template_id, target_id)
        if not await require_totp(callback, state, services, action="key_templates_apply"):
            return
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    # The check and the start have no await between them: a double tap starts one run.
    if runner.running:
        await safe_callback_answer(callback, t("aio_already_running"), show_alert=True)
        return
    runner.start(run_apply(svc, callback.message, callback.from_user.id, template_id, target_id, title))
    await safe_callback_answer(callback, t("aio_started"))


async def run_apply(
    svc: KeyTemplateService,
    message: Message | InaccessibleMessage,
    actor_user_id: int,
    template_id: int,
    target_id: int | None,
    title: str,
    *,
    timer: Timer | None = None,
) -> None:
    """The background run: progress while it goes, the report when done. Never raises."""
    progress = ProgressReporter(message, title, timer=timer)
    try:
        await progress.start()
        summary = await progress.view.run(svc.apply(
            actor_user_id, template_id, target_id=target_id, on_progress=progress, should_stop=runner.stop_requested,
        ))
        await progress.finish(reconcile_report_text(h(title), summary), kb.template_back_keyboard(template_id))
    except Exception as exc:
        logger.exception("Template apply failed")
        await progress.finish(t("aio_failed", title=h(title), error=h(service_error_text(exc))),
                              kb.template_back_keyboard(template_id), ok=False)


# ── placeholders ─────────────────────────────────────────────────────────────


def _placeholders_text(items: tuple[Placeholder, ...]) -> str:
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
        svc = await _enter(callback, services)
        if svc is None:
            return
        await _drop_input(state)
        items = await svc.placeholders()
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, _placeholders_text(items),
                                     reply_markup=kb.placeholders_keyboard(items))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "tpl:pha")
async def tpl_placeholder_ask(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Ask for «имя = значение» (or «имя@сервер = значение»)."""
    try:
        svc = await _enter(callback, services)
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
        svc = await _enter_message(message, state, services)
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
        await message.answer(_placeholders_text(items), reply_markup=kb.placeholders_keyboard(items))
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.startswith("tpl:phx:"))
async def tpl_placeholder_delete(callback: CallbackQuery, services: Services) -> None:
    """Delete a placeholder — refused while a name template uses it."""
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.from_user is None or callback.data is None:
            return
        name = callback.data.removeprefix("tpl:phx:")
        if not PLACEHOLDER_NAME_RE.match(name):
            raise InvalidCallbackData(t("invalid_callback_btn"))
        await svc.delete_placeholder(callback.from_user.id, name)
        items = await svc.placeholders()
        await safe_callback_answer(callback, t("tpl_deleted"))
        await safe_edit_message_text(callback.message, _placeholders_text(items),
                                     reply_markup=kb.placeholders_keyboard(items))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── single keys ──────────────────────────────────────────────────────────────


def _singles_text(singles: dict[str, SingleType]) -> str:
    lines = [t("tpl_sg_title"), "", t("tpl_sg_intro"), ""]
    for member in MEMBERS:
        single = singles.get(member)
        if single is None:
            continue
        name = code(single.name) if single.name else t("tpl_sg_name_today")
        lines.append(f"• {h(kb.member_label(member))} — {t(f'tpl_vis_{single.visibility}')}; {name}")
    return "\n".join(lines)


def _single_index(data: str, prefix: str) -> int:
    (index,) = _ints(data, prefix, 1)
    if index >= len(MEMBERS):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return index


async def _show_single(message: Message | InaccessibleMessage | None, svc: KeyTemplateService, index: int) -> None:
    single = (await svc.single_types())[MEMBERS[index]]
    name = code(single.name) if single.name else t("tpl_sg_name_today")
    text = "\n".join([
        t("tpl_sg_one", member=h(kb.member_label(single.member)), who=t(f"tpl_vis_{single.visibility}"), name=name),
        "",
        _placeholders_help(list(await svc.placeholders())),
        t("tpl_sg_no_n"),
    ])
    await safe_edit_message_text(message, text, reply_markup=kb.single_keyboard(index, single))


@router.callback_query(F.data == "tpl:sg")
async def tpl_singles(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """The single key types: who may issue each, its name."""
    try:
        svc = await _enter(callback, services)
        if svc is None:
            return
        await _drop_input(state)
        singles = await svc.single_types()
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, _singles_text(singles), reply_markup=kb.singles_keyboard(singles))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:sgm:"))
async def tpl_single(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    try:
        svc = await _enter(callback, services)
        if svc is None or callback.data is None:
            return
        await _drop_input(state)
        index = _single_index(callback.data, "tpl:sgm:")
        await safe_callback_answer(callback)
        await _show_single(callback.message, svc, index)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("tpl:sgv:") | F.data.startswith("tpl:sgc:"))
async def tpl_single_change(callback: CallbackQuery, services: Services) -> None:
    """Who may issue it (v: every approved ⇄ the admins), or back to today's name (c)."""
    try:
        svc = await _enter(callback, services)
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
        svc = await _enter(callback, services)
        if svc is None or callback.data is None:
            return
        index = _single_index(callback.data, "tpl:sgn:")
        await state.set_state(KeyTemplateStates.single_name)
        await state.update_data(tpl_single=index)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message,
            f"{t('tpl_member_name_ask')}\n\n{_placeholders_help(list(await svc.placeholders()))}\n{t('tpl_sg_no_n')}",
            reply_markup=kb.input_cancel_keyboard(f"tpl:sgm:{index}"),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(KeyTemplateStates.single_name)
async def tpl_single_name_input(message: Message, state: FSMContext, services: Services) -> None:
    """The single key's name template: the next link of every such key shows it."""
    try:
        svc = await _enter_message(message, state, services)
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
        await message.answer(_singles_text(singles), reply_markup=kb.singles_keyboard(singles))
    except Exception as exc:
        await answer_message_error(message, exc)
