"""The buttons of a backend in trouble (services/backend_recovery.py, bot/backend_health_views.py).

* ``bh:check`` — «🔁 Проверить сейчас» on «🔍 Диагностика серверов» and under the message about a
  fault: the reconcile of a start, for every backend it knows. The message becomes the diagnostics.
* ``bh:rm:<backend>:<tag>`` — «🗑 Убрать из конфига»: THIS message becomes the plan with
  «✅ Подтвердить» / «✖️ Отмена», or, with TOTP, the code prompt (bot/totp_gate.py, in place).
* ``bh:rmok:<backend>:<tag>`` — the client goes through the adapter's usual path (backup, check,
  apply), and the backend is checked at once.

The tag is a hash of the client's identity: the services look for it in the config again and refuse
one that a key owns by now. SUPERADMIN only, every handler checks it.
"""

from __future__ import annotations

import logging
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot import nav
from bot.backend_health_views import CHECK, PREFIX, REMOVABLE, diagnostics_screen, entry_name, outcome_lines
from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import ProgressMessage, steps_of
from bot.totp_gate import Resume, register_resume, require_totp_in_place
from i18n import t
from services.backend_health import BackendType, UnknownEntry, backend_label
from services.errors import NotFound, ServiceError
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)
_TAGGED = r":(xray|awg):[0-9a-f]{12}"


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _progress_edit(message: object, text: str, *, reply_markup: InlineKeyboardMarkup | None = None) -> bool:
    return await safe_edit_message_text(message, text, reply_markup=reply_markup)  # type: ignore[arg-type]


async def _show(message: Message, services: Services, head: list[str]) -> None:
    text, markup = await diagnostics_screen(services, head)
    await safe_edit_message_text(message, text, reply_markup=markup)


@router.callback_query(F.data == CHECK)
async def backend_check(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        recovery = services.backend_recovery
        if recovery is None or recovery.checking:
            await safe_callback_answer(callback, t("backend_check_running"), show_alert=True)
            return
        await safe_callback_answer(callback)
        message = cast(Message, callback.message)
        names = ", ".join(backend_label(backend) for backend in recovery.targets)
        view = ProgressMessage(message, t("backend_check_title"), steps_of([("check", t("backend_check_step", names=names))]),
                               edit=_progress_edit)
        view.start("check")
        await view.push(force=True)
        await _show(message, services, outcome_lines(await view.run(recovery.check_now())))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🗑 Убрать из конфига» ────────────────────────────────────────────────────
def _target(services: Services, data: str) -> tuple[BackendType, UnknownEntry]:
    """The backend and the entry of a button; NotFound when the mark is about another one by now."""
    _prefix, _verb, name, tag = data.split(":")
    backend = REMOVABLE[name]
    mark = services.backend_health.mark_of(backend)
    if mark is None or mark.unknown is None or mark.unknown.tag != tag:
        raise NotFound("the button is out of date", key="err_backend_unknown_gone")
    return backend, mark.unknown


def plan_text(backend: BackendType, entry: UnknownEntry, *, needs_code: bool = False) -> str:
    confirm = "backend_unknown_confirm_code" if needs_code else "backend_unknown_confirm"
    return "\n\n".join([t("backend_unknown_title", label=h(backend_label(backend))),
                        t("backend_unknown_plan", name=code(entry_name(entry))), t(confirm)])


async def _remove(message: Message, actor: int, backend: BackendType, entry: UnknownEntry, services: Services) -> None:
    name = entry_name(entry)
    view = ProgressMessage(message, t("backend_unknown_title", label=h(backend_label(backend))),
                           steps_of([("remove", t("backend_unknown_step", name=name)), ("check", t("backend_unknown_step_check"))]),
                           edit=_progress_edit)
    view.start("remove")
    await view.push(force=True)
    remove = services.xray.remove_unknown_client if backend == REMOVABLE["xray"] else services.awg.remove_unknown_peer
    try:
        await view.run(remove(actor, entry.tag))
    except ServiceError as exc:
        await _show(message, services, [t("backend_unknown_failed", error=h(service_error_text(exc)))])
        return
    except Exception as exc:
        logger.exception("The unknown client of %s was not removed", backend.value)
        await _show(message, services, [t("backend_unknown_failed", error=h(service_error_text(exc)))])
        return
    head = [t("backend_unknown_done", name=code(name))]
    if services.backend_recovery is not None:
        view.start("check")
        await view.push(force=True)
        head += outcome_lines({backend: await view.run(services.backend_recovery.entry_removed(backend, name))})
    await _show(message, services, head)


@router.callback_query(F.data.regexp(rf"^{PREFIX}(rm|rmok){_TAGGED}$"))
async def backend_unknown_remove(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.data is not None and callback.message is not None
        backend, entry = _target(services, callback.data)
        resume = f"{PREFIX}rmok:{backend.value}:{entry.tag}"
        if not await require_totp_in_place(
            callback, state, services, action="backend_unknown_remove", screen=plan_text(backend, entry, needs_code=True),
            resume=resume, back="admin:diagnostics", edit=safe_edit_message_text,
        ):
            return
        if callback.data.startswith(f"{PREFIX}rm:"):
            await safe_callback_answer(callback)
            await safe_edit_message_text(callback.message, plan_text(backend, entry), reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [nav.button(t("btn_backend_unknown_confirm"), resume)],
                    [nav.button(t("btn_cancel"), "admin:diagnostics")],
                ]))
            return
        await safe_callback_answer(callback)
        await _remove(cast(Message, callback.message), callback.from_user.id, backend, entry, services)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@register_resume(rf"{PREFIX}rmok{_TAGGED}")
async def backend_unknown_remove_resume(resume: Resume) -> None:
    """A correct TOTP code on the plan: it was the confirmation — the client goes now."""
    try:
        await require_superadmin(resume.services, resume.user.id)
        backend, entry = _target(resume.services, resume.data)
    except ServiceError as exc:
        await _show(resume.message, resume.services, [h(service_error_text(exc))])
        return
    await _remove(resume.message, resume.user.id, backend, entry, resume.services)
