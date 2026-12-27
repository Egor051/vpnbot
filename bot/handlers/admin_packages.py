"""«📦 Пакеты» — the OS packages of the main server and the relays (docs/packages.md).

SUPERADMIN only. The callbacks are bot/packages_views.py's list. The main server's upgrade
is a run of the wizard's ``packages`` mode — its plan (a fresh check), then «✅ Применить»
(bot/handlers/admin_wizard.py), both behind TOTP ``wizard_packages``; a relay's shows its plan,
starts on the relay behind TOTP ``packages_relay``, and its report lands in this message
(services/packages.py follows it, across the bot's restart). main goes last: while relays wait
for their 🔴 packages, main's say so first. While another relay is upgraded
the screen says which one and offers the queue button; a start that is refused after its progress
began puts the reason in its place. The setting is TOTP
``packages_settings``: ``auto_security`` installs without asking; so are the admin's own labels:
they decide what «всё, кроме 🔴» and «только 🟢» install. Who installs the security updates, and
which of them without asking — TOTP ``packages_security``: main's part is a wizard run whose
confirmation is the bot's own plan, the relays follow in the background.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message

from bot.container import Services
from bot.fsm.states import PackagesStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text, show_callback_error
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.packages_plan_views import (
    label_ask_keyboard,
    label_keyboard,
    label_text,
    labels_keyboard,
    labels_text,
    plan_keyboard,
    plan_text,
    relays_first,
    relays_plan_keyboard,
    relays_plan_text,
)
from bot import packages_security_views as security_views
from bot.packages_notice_views import level_name, levels_keyboard, levels_text
from bot.packages_question import FILE_NAME, message_part, question
from bot.packages_views import (
    ago_text,
    back_keyboard,
    host_keyboard,
    host_text,
    mode_label,
    mode_text,
    packages_keyboard,
    packages_text,
    queue_offer,
    queued_text,
    relays_keyboard,
)
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import working, reading
from bot.totp_gate import require_totp
from bot.wizard_views import mode_title, run_view
from i18n import t
from models.dto import WizardRun
from services.errors import InvalidOperation, ServiceError
from services.package_labels import ICONS, RISKS, checked_name
from services.package_security import BOT
from services.packages import ALL_SCOPES, MODES, HostPackages, PackagesService, RunningChain
from services.packages_notices import LEVELS
from services.wizard import WizardService
from utils.display_time import when
from utils.formatting import h

logger = logging.getLogger(__name__)
router = Router()

# The scopes of the buttons, and those of the bot's own runs: «🩹 Доделать» repeats such a one.
RUN_SCOPE = f"({'|'.join(ALL_SCOPES)})"


def _service(services: Services) -> PackagesService:
    service = getattr(services, "packages", None)
    if service is None:
        raise ServiceError("пакеты ОС не подключены", key="packages_unavailable")
    return cast(PackagesService, service)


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


async def _show_menu(callback: CallbackQuery, service: PackagesService, notice: str | None = None) -> None:
    main = await service.main()
    relays = await service.relays_overview()
    settings = await service.settings()
    await safe_edit_message_text(callback.message, packages_text(main, relays, settings, notice, await service.troubles()),
                                 reply_markup=packages_keyboard(main, relays, settings))


async def _host(service: PackagesService, target: str) -> tuple[HostPackages | None, str]:
    if target == "main":
        return await service.main(), "main"
    for relay, host in await service.relays_overview():
        if str(relay.id) == target:
            return host, relay.name
    raise ServiceError("relay не найден", key="err_relay_not_found")


@router.callback_query(F.data == "pkg:menu")
async def packages_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        await safe_callback_answer(callback)
        await _show_menu(callback, _service(services))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _listed(service: PackagesService, actor: int, target: str, *, kept: bool = False) -> tuple[HostPackages | None, str]:
    """A host with every package of its last check: main's file, a relay asked over ssh."""
    if target == "main":
        return await service.main(), "main"
    for relay, _ in await service.relays_overview():
        if str(relay.id) == target:
            return await service.relay_host(actor, relay, kept=kept), relay.name
    raise ServiceError("relay не найден", key="err_relay_not_found")


@router.callback_query(F.data.regexp(r"^pkg:h:(main|[1-9][0-9]{0,9})(:[0-9]{1,2})?$"))
async def packages_host(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        parts = callback.data.split(":")
        target, page = parts[2], int(parts[3]) if len(parts) > 3 else 0
        service = _service(services)
        await _host(service, target)  # still there: a refusal after the answer below would not be seen
        await safe_callback_answer(callback)
        async with reading(callback.message, t("packages_title")):
            host, name = await _listed(service, callback.from_user.id, target, kept=len(parts) > 3)
        trouble = (await service.troubles()).get(host.key) if host is not None else None
        await safe_edit_message_text(callback.message, host_text(host, name, page=page, trouble=trouble),
                                     reply_markup=host_keyboard(host, target, page))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:chk:([1-9][0-9]{0,9})$"))
async def packages_check_relay(callback: CallbackQuery, services: Services) -> None:
    """A fresh check on a relay (apt-get update there: up to a few minutes)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        target = callback.data.rsplit(":", 1)[-1]
        service = _service(services)
        host, name = await _host(service, target)
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, f"📦 <b>{h(name)}</b>", t("packages_step_check"), handled=(Exception,)):
                host = await service.refresh_relay(callback.from_user.id, int(target), name) or host
            notice = t("packages_refreshed")
        except Exception as exc:
            if not isinstance(exc, ServiceError):
                logger.exception("The packages check of relay %s broke off", target)
            notice = t("packages_refresh_failed", error=h(service_error_text(exc)))
        await safe_edit_message_text(callback.message, host_text(host, name, notice), reply_markup=host_keyboard(host, target))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "pkg:chk:main")
async def packages_check_main(callback: CallbackQuery, services: Services) -> None:
    """A fresh check of the main server: a wizard run that only checks (nothing to confirm)."""
    try:
        if not await _guard(callback, services):
            return
        service = _service(services)
        assert callback.from_user is not None and callback.message is not None
        actor, chat, message = callback.from_user.id, callback.message.chat.id, callback.message.message_id
        await _main_run(callback, services, lambda: service.check_main(actor, chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _main_run(callback: CallbackQuery, services: Services, start: Callable[[], Awaitable[WizardRun]]) -> None:
    """A run of the wizard's ``packages`` mode; the screen becomes its message."""
    wizard = _wizard(services)
    active = await wizard.active()
    if active is not None:
        await safe_callback_answer(callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)),
                                   show_alert=True)
        return
    async with wizard.exclusive():
        run = await start()
        await safe_callback_answer(callback, t("wizard_started", id=run.id))
        text, markup = run_view(run, await wizard.snapshot(run.id))
        await safe_edit_message_text(cast(Message, callback.message), text, reply_markup=markup)


def _is_its_message(callback: CallbackQuery, running: RunningChain) -> bool:
    return (callback.message is not None and running.message_id == callback.message.message_id
            and running.chat_id == callback.message.chat.id)


async def _offer_queue(callback: CallbackQuery, service: PackagesService, running: RunningChain, target: str,
                       relay_ids: list[int], scope: str, *, repair: bool) -> None:
    """A relay is upgraded now: which one, and the queue button for *relay_ids*."""
    if _is_its_message(callback, running):
        # A second press under the run's own progress: that message stays the run's.
        await safe_callback_answer(callback, t("packages_relay_busy", name=running.relay), show_alert=True)
        return
    names = {relay.id: relay.name for relay, _ in await service.relays_overview()}
    text, markup = queue_offer(running, names, relay_ids, target, scope, repair=repair)
    await safe_callback_answer(callback)
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _start_relays(callback: CallbackQuery, service: PackagesService, target: str, relay_ids: list[int], scope: str, *,
                        repair: bool = False, remove: str = "") -> None:
    """The upgrade on *relay_ids*; its progress moves in this message from the first moment
    (bot/packages_report.py). A refusal is seen: before it as the queue's offer, after it — in
    its place (never a message that hangs)."""
    assert callback.from_user is not None and callback.message is not None
    running = await service.running_chain()
    if running is not None:
        await _offer_queue(callback, service, running, target, relay_ids, scope, repair=repair)
        return
    await safe_callback_answer(callback)
    try:
        await service.start_relays(callback.from_user.id, relay_ids, scope, chat_id=callback.message.chat.id,
                                   message_id=callback.message.message_id, repair=repair, remove=remove)
    except Exception as exc:
        # Another start was a moment earlier: the same offer.
        busy = isinstance(exc, InvalidOperation) and exc.key == "packages_relay_busy"
        running = await service.running_chain() if busy else None
        if running is None:
            await show_callback_error(callback, exc, back_keyboard())
        elif not _is_its_message(callback, running):
            await _offer_queue(callback, service, running, target, relay_ids, scope, repair=repair)


async def _start_main(callback: CallbackQuery, state: FSMContext, services: Services, scope: str, *, repair: bool = False,
                      remove: str = "") -> None:
    """main's plan: a run of the wizard's ``packages`` mode, behind its TOTP."""
    assert callback.from_user is not None and callback.message is not None
    if await _wizard(services).active() is None and not await require_totp(callback, state, services, action="wizard_packages"):
        return
    service = _service(services)
    actor, chat, message = callback.from_user.id, callback.message.chat.id, callback.message.message_id
    await _main_run(callback, services, lambda: service.start_main(actor, scope, chat_id=chat, message_id=message, repair=repair,
                                                                 remove=remove))


@router.callback_query(F.data.regexp(r"^pkg:(go|now):main:(all|nored|green|security)$"))
async def packages_go_main(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """main's upgrade: the wizard's plan. ``go`` with 🔴 packages while relays still wait for theirs
    says first that main goes last; ``now``: main all the same."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _p, what, _main, scope = callback.data.split(":")
        waiting = await _service(services).relays_before_main(scope) if what == "go" else []
        if waiting:
            await safe_callback_answer(callback)
            text, markup = relays_first(waiting, scope)
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
            return
        await _start_main(callback, state, services, scope)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:go:([1-9][0-9]{0,9}):(all|nored|green|security)$"))
async def packages_plan(callback: CallbackQuery, services: Services) -> None:
    """What the upgrade would install on a relay: simulated there, nothing is changed."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        _p, _go, target, scope = callback.data.split(":")
        service = _service(services)
        _host_now, name = await _host(service, target)
        await safe_callback_answer(callback)
        try:
            async with working(callback.message, f"📦 <b>{h(name)}</b>", t("packages_step_plan"), handled=(Exception,)):
                plan = await service.plan_relay(callback.from_user.id, int(target), scope)
        except Exception as exc:
            await show_callback_error(callback, exc, back_keyboard())
            return
        checked = f"{when(plan.checked_at)} ({ago_text(plan.checked_at)})"
        await safe_edit_message_text(callback.message, plan_text(plan, checked), reply_markup=plan_keyboard(plan))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^pkg:(ok|fix):(main|[1-9][0-9]{{0,9}}):{RUN_SCOPE}$|^pkg:rm:(main|[1-9][0-9]{{0,9}}):{RUN_SCOPE}:[0-9a-f]{{16}}$"))
async def packages_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The upgrade of one host: a relay — started there. ``fix``: «🩹 Доделать» —
    the packages are put in order before it; main's is the wizard's run. ``rm``: the same with the
    removal of exactly the packages the message above the button lists."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        _p, what, target, scope, *listed = callback.data.split(":")
        repair, remove = what in ("fix", "rm"), listed[0] if listed else ""
        service = _service(services)
        if target == "main":
            await _start_main(callback, state, services, scope, repair=repair, remove=remove)
            return
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        await _host(service, target)  # still ours
        await _start_relays(callback, service, target, [int(target)], scope, repair=repair, remove=remove)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "pkg:rel")
async def packages_relays(callback: CallbackQuery, services: Services) -> None:
    """Every relay at once: which packages."""
    try:
        if not await _guard(callback, services):
            return
        relays = await _service(services).relays_overview()
        if not relays:
            await safe_callback_answer(callback, t("packages_no_relays"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("packages_relays_ask"), reply_markup=relays_keyboard(
            any(host is not None and host.labelled for _, host in relays)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:all:(all|nored|green|security)$"))
async def packages_plan_relays(callback: CallbackQuery, services: Services) -> None:
    """Every relay: in which order, how many packages, main last."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        scope = callback.data.rsplit(":", 1)[-1]
        order = await _service(services).plan_relays(callback.from_user.id)
        if not order:
            await safe_callback_answer(callback, t("packages_no_relays"), show_alert=True)
            return
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, relays_plan_text(order, scope), reply_markup=relays_plan_keyboard(scope))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:allok:(all|nored|green|security)$"))
async def packages_all_relays(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """Every relay, one at a time (the service keeps the order); the progress edits this message."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        scope = callback.data.rsplit(":", 1)[-1]
        service = _service(services)
        ids = sorted(relay.id for relay, _ in await service.relays_overview())
        if not ids:
            await safe_callback_answer(callback, t("packages_no_relays"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        await _start_relays(callback, service, "all", ids, scope)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^pkg:q:(all|[1-9][0-9]{{0,9}}):{RUN_SCOPE}(:fix)?$"))
async def packages_queue(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The queue button: after the relay that is upgraded now (it ended meanwhile: started at once)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        parts = callback.data.split(":")
        target, scope, repair = parts[2], parts[3], len(parts) > 4
        service = _service(services)
        if target == "all":
            ids = sorted(relay.id for relay, _ in await service.relays_overview())
        else:
            await _host(service, target)  # still ours
            ids = [int(target)]
        if not await require_totp(callback, state, services, action="packages_relay"):
            return
        if await service.running_chain() is None:
            await _start_relays(callback, service, target, ids, scope, repair=repair)
            return
        queued = await service.enqueue(callback.from_user.id, ids, scope, chat_id=callback.message.chat.id,
                                       message_id=callback.message.message_id, repair=repair)
        await safe_callback_answer(callback)
        if queued.running:  # "": the chain ended a moment ago and they run now — their progress comes here
            await safe_edit_message_text(callback.message, queued_text(queued, scope), reply_markup=back_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "pkg:mode")
async def packages_settings(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The mode: the other one (TOTP: auto installs without asking). The window is a list of its
    own (bot/handlers/admin_schedule.py)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None
        service = _service(services)
        if (await service.settings()).security.owner == BOT:
            # No code for what is refused anyway (PackagesService.set_mode).
            await safe_callback_answer(callback, t("packages_security_mode_locked"), show_alert=True)
            return
        if not await require_totp(callback, state, services, action="packages_settings"):
            return
        current = await service.settings()
        settings = await service.set_mode(callback.from_user.id, MODES[(MODES.index(current.mode) + 1) % len(MODES)])
        await safe_callback_answer(callback, t("packages_mode_set", mode=mode_text(settings.mode, await service.mode_idle())))
        await _show_menu(callback, service)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «🔔 Уведомления»: what the bot tells of by itself ────────────────────────
@router.callback_query(F.data == "pkg:ntf")
async def packages_notices(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        settings = await _service(services).settings()
        await safe_edit_message_text(callback.message, levels_text(settings), reply_markup=levels_keyboard(settings))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^pkg:ntf:({'|'.join(LEVELS)})$"))
async def packages_notices_set(callback: CallbackQuery, services: Services) -> None:
    """The level (no code: it installs nothing and opens nothing; the change is audited)."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        settings = await _service(services).set_notices(callback.from_user.id, callback.data.rsplit(":", 1)[-1])
        await safe_callback_answer(callback, t("packages_notices_set", level=level_name(settings.notices)))
        await safe_edit_message_text(callback.message, levels_text(settings), reply_markup=levels_keyboard(settings))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:ai:(main|[1-9][0-9]{0,9})$"))
async def packages_ai(callback: CallbackQuery, services: Services) -> None:
    """The question for a neural network: a message to copy and the whole of it as a file."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        target = callback.data.rsplit(":", 1)[-1]
        service = _service(services)
        host, _name = await _listed(service, callback.from_user.id, target, kept=True)
        if host is None or not host.packages:
            await safe_callback_answer(callback, t("packages_ai_empty"), show_alert=True)
            return
        role = "main"
        if target != "main":
            role = next("internal" if relay.internal else "external" for relay, _ in await service.relays_overview()
                        if str(relay.id) == target)
        await safe_callback_answer(callback)
        text = question(host, role)
        part, cut = message_part(text)
        message = cast(Message, callback.message)
        await message.answer(f"<pre>{h(part)}</pre>" + (t("packages_ai_cut") if cut else ""))
        await message.answer_document(BufferedInputFile(text.encode("utf-8"), filename=FILE_NAME), caption=t("packages_ai_caption"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── who installs the security updates ───────────────────────────────────────
async def _security_screen(callback: CallbackQuery, service: PackagesService, notice: str = "") -> None:
    settings = await service.settings()
    hosts = await service.security.hosts(settings.security)
    await safe_edit_message_text(callback.message, security_views.security_text(settings, hosts, notice),
                                 reply_markup=security_views.security_keyboard(settings.security, hosts))


async def _security_plan(callback: CallbackQuery, service: PackagesService, owner: str) -> None:
    settings = await service.settings()
    mode = "auto_security" if owner == BOT else await service.stored_mode()
    await safe_edit_message_text(
        callback.message, security_views.plan_text(owner, settings, await service.security.hosts(settings.security), mode_label(mode)),
        reply_markup=security_views.plan_keyboard(owner, settings.security.at))


@router.callback_query(F.data == "pkg:sec")
async def packages_security(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await safe_callback_answer(callback)
        await _security_screen(callback, _service(services))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:sec:(bot|ubuntu)$"))
async def packages_security_plan(callback: CallbackQuery, services: Services) -> None:
    """What a change means on every host; nothing is changed yet."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await safe_callback_answer(callback)
        await _security_plan(callback, _service(services), callback.data.rsplit(":", 1)[-1])
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:secok:(bot|ubuntu):[0-9]{1,11}$"))
async def packages_security_go(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The change: main in the wizard's run, whose message this becomes, the relays beside it."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None and callback.message is not None
        _p, _secok, owner, seen = callback.data.split(":")
        service = _service(services)
        if (await service.security.choice()).at != int(seen):
            # A plan of an earlier choice: what the change means now.
            await safe_callback_answer(callback, t("packages_security_stale"), show_alert=True)
            await _security_plan(callback, service, owner)
            return
        if not await require_totp(callback, state, services, action="packages_security"):
            return
        actor, chat, message = callback.from_user.id, callback.message.chat.id, callback.message.message_id
        await _main_run(callback, services, lambda: service.security.choose(
            actor, owner, int(seen), chat_id=chat, message_id=message))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^pkg:seca:(all|nored|green)$"))
async def packages_security_auto(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """What the bot installs without asking."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        if not await require_totp(callback, state, services, action="packages_security"):
            return
        service = _service(services)
        await service.security.set_auto(callback.from_user.id, callback.data.rsplit(":", 1)[-1])
        await safe_callback_answer(callback)
        await _security_screen(callback, service, t("packages_security_auto_set"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the admin's labels ───────────────────────────────────────────────────────
NAME = r"[a-z0-9][a-z0-9+.-]{1,54}"


async def _label_screen(service: PackagesService, name: str) -> tuple[str, InlineKeyboardMarkup]:
    own = (await service.labels()).get(name)
    return label_text(name, own, await service.find_package(name)), label_keyboard(name, own)


@router.callback_query(F.data == "pkg:lab")
async def packages_labels(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        await safe_callback_answer(callback)
        labels = await _service(services).labels()
        await safe_edit_message_text(callback.message, labels_text(labels), reply_markup=labels_keyboard(labels))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "pkg:lab:new")
async def packages_label_new(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The name is typed: a package need not be in today's updates."""
    try:
        if not await _guard(callback, services):
            return
        await state.set_state(PackagesStates.label_name)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, t("packages_label_ask"), reply_markup=label_ask_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(PackagesStates.label_name)
async def packages_label_name(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
            return
        await require_superadmin(services, message.from_user.id)
        try:
            name = checked_name(message.text or "")
        except ServiceError as exc:
            await message.answer(h(service_error_text(exc)), reply_markup=label_ask_keyboard())
            return
        await state.clear()
        text, markup = await _label_screen(_service(services), name)
        await message.answer(text, reply_markup=markup)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(rf"^pkg:l:{NAME}$"))
async def packages_label(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None
        await safe_callback_answer(callback)
        text, markup = await _label_screen(_service(services), callback.data.removeprefix("pkg:l:"))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(rf"^pkg:ls:[ryg0]:{NAME}$"))
async def packages_label_set(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The admin's own label (0 — by the rules again): it decides what the sets by label install."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.data is not None and callback.from_user is not None
        if not await require_totp(callback, state, services, action="packages_settings"):
            return
        _p, _ls, letter, name = callback.data.split(":", 3)
        service = _service(services)
        risk = next((r for r in RISKS if r[0] == letter), None)
        labels = await service.set_label(callback.from_user.id, name, risk)
        await safe_callback_answer(callback)
        notice = t("packages_label_set", icon=ICONS[risk], name=h(name)) if risk else t("packages_label_reset", name=h(name))
        await safe_edit_message_text(callback.message, labels_text(labels, notice), reply_markup=labels_keyboard(labels))
    except Exception as exc:
        await answer_callback_error(callback, exc)
