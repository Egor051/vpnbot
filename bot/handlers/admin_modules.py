
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from bot import nav
from bot.container import Services
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, service_error_text
from bot.keyboards.admin_modules import (
    module_disable_confirm1_keyboard,
    module_disable_confirm2_keyboard,
    module_enable_confirm_keyboard,
    module_env_on_keyboard,
    module_reinstall_keyboard,
    module_uninstall_plan_keyboard,
    modules_panel_keyboard,
)
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback
from bot.progress import working
from bot.totp_gate import require_totp
from bot.uninstall_texts import uninstall_plan_text, uninstall_report_text
from bot.wizard_views import mode_title, run_view
from config.settings_catalog import PROTOCOL_FLAGS
from i18n import t
from repositories.protocol_modules import PROTOCOL_DISPLAY, PROTOCOL_NAMES, ProtocolModule
from services.proxy_endpoint import PROXY_KINDS
from services.errors import ServiceError
from services.protocol_uninstall import PlanChangedError, ProtocolUninstallService, UninstallPlan
from services.service_text import say
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)


def _uninstall(services: Services) -> ProtocolUninstallService | None:
    return getattr(services, "protocol_uninstall", None)


def _uninstalled(services: Services) -> frozenset[str]:
    """Protocols removed from the host (their marker), for the panel."""
    uninstall = _uninstall(services)
    return uninstall.registry.names if uninstall is not None else frozenset()


def _env_off(services: Services) -> frozenset[str]:
    """Protocols switched off in ``.env`` — the toggle cannot turn those on."""
    settings = getattr(services, "settings", None)
    if settings is None:
        return frozenset()
    off: set[str] = set()
    hy2_ready = getattr(settings, "is_hysteria2_ready", None)
    if not (getattr(settings, "hysteria2_enabled", False) and callable(hy2_ready) and hy2_ready()):
        off.add("hysteria2")
    if not getattr(settings, "socks5_enabled", False):
        off.add("socks5")
    if not getattr(settings, "mtproto_enabled", False):
        off.add("mtproto")
    return frozenset(off)


def _not_installed(services: Services) -> frozenset[str]:
    """Protocols the bot can install that are not on the host (services/protocol_install.py)."""
    install = getattr(services, "protocol_install", None)
    return install.missing() if install is not None else frozenset()


def _panel_markup(services: Services, modules: list[ProtocolModule], *, unfinished: frozenset[str] = frozenset()) -> InlineKeyboardMarkup:
    """*unfinished*: a removal that has just stopped half-way, by its own report."""
    install = getattr(services, "protocol_install", None)
    back = install.returnable() if install is not None else frozenset()
    return modules_panel_keyboard(modules, _uninstalled(services), _env_off(services), _not_installed(services), back | unfinished)


@router.callback_query(F.data == "admin:modules")
async def admin_modules_panel(callback: CallbackQuery, services: Services) -> None:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        modules = await services.modules.get_all()
        await safe_edit_message_text(
            callback.message,
            t("modules_panel_title"),
            reply_markup=_panel_markup(services, modules),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:module:disable:[a-z0-9]+$"))
async def admin_module_disable_step1(callback: CallbackQuery, services: Services) -> None:
    """First disable confirmation step."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-1]
        if name not in PROTOCOL_NAMES:
            return
        label = PROTOCOL_DISPLAY.get(name, name)
        await safe_edit_message_text(
            callback.message,
            t("module_disable_confirm1", label=label),
            reply_markup=module_disable_confirm1_keyboard(name),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:module:disable:[a-z0-9]+:2$"))
async def admin_module_disable_step2(callback: CallbackQuery, services: Services) -> None:
    """Second disable confirmation step."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-2]
        if name not in PROTOCOL_NAMES:
            return
        label = PROTOCOL_DISPLAY.get(name, name)
        await safe_edit_message_text(
            callback.message,
            t("module_disable_confirm2", label=label),
            reply_markup=module_disable_confirm2_keyboard(name),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:module:disable:[a-z0-9]+:exec$"))
async def admin_module_disable_exec(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Execute protocol disable: delete all data and mark as disabled.

    Dangerous (every key and access of the protocol is deleted): asks the TOTP code
    first when the superadmin has it enabled (bot/totp_gate.py).
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        await safe_callback_answer(callback)
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-2]
        if name not in PROTOCOL_NAMES:
            await safe_callback_answer(callback)
            return
        if not await require_totp(callback, state, services, action="protocol_disable"):
            return
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    await safe_callback_answer(callback)
    try:
        label = PROTOCOL_DISPLAY.get(name, name)
        async with working(callback.message, t("module_disable_title", label=label), [("purge", t("module_step_purge"))],
                           handled=(Exception,)) as view:
            await _bring_back(services, name)
            deleted, failed = await services.modules.disable_protocol(name, callback.from_user.id, on_stage=view.stage)
        modules = await services.modules.get_all()
        text = t("module_disabled_ok", label=label, deleted=deleted)
        if failed > 0:
            text += "\n\n" + t("module_disabled_partial", failed=failed)
        text += await _relays_follow(services, name)
        markup = _panel_markup(services, modules)
        if failed > 0:
            again = InlineKeyboardButton(text=t("btn_module_disable_again"), callback_data=nav.cb(f"admin:module:disable:{name}:exec"))
            markup = InlineKeyboardMarkup(inline_keyboard=[[again], *markup.inline_keyboard])
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await _failed_after_answer(callback, services, exc, name, "disable")


async def _bring_back(services: Services, name: str) -> None:
    """A degraded backend refuses the revocations the disable is about to ask for, and once the
    module is off the background leaves it alone (services/backend_recovery.py): one check first."""
    recovery = getattr(services, "backend_recovery", None)
    backend = next((b for b, target in recovery.targets.items() if target.module == name), None) if recovery else None
    if recovery is not None and backend is not None and services.backend_health.mark_of(backend) is not None:
        await recovery.check_one(backend)


async def _failed_after_answer(callback: CallbackQuery, services: Services, exc: Exception, name: str, verb: str) -> None:
    """The callback was answered already: a second answer would be dropped as
    stale and the error lost — it goes into the message, under the panel's buttons."""
    if isinstance(exc, ServiceError):
        text = service_error_text(exc)
    else:
        logger.exception("Protocol %s %s crashed", name, verb)
        text = t("internal_error")
    markup: InlineKeyboardMarkup | None = None
    try:
        markup = _panel_markup(services, await services.modules.get_all())
    except Exception as panel_exc:
        logger.warning("Protocol %s %s: the panel could not be read (%s)", name, verb, type(panel_exc).__name__)
    assert callback.message is not None
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


async def _relays_follow(services: Services, name: str) -> str:
    """A proxying module switched on/off: the relays that carry its port take it or drop it
    (services/relay_failover.py), in the background."""
    failover = getattr(services, "relay_failover", None)
    if name not in PROXY_KINDS or failover is None:
        return ""
    failover.sync_in_background()
    carried = failover.config.proxy or (await failover.fallback.view()).in_use
    return "\n" + t("module_relays_follow") if carried else ""


@router.callback_query(F.data.regexp(r"^admin:module:enable:[a-z0-9]+$"))
async def admin_module_enable_confirm(callback: CallbackQuery, services: Services) -> None:
    """Show enable confirmation."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-1]
        if name not in PROTOCOL_NAMES:
            return
        if name in _uninstalled(services):
            # Removed from the host: switching the toggle back would offer a backend
            # that is not there. Only a reinstall (and the marker gone) helps — offered
            # here for a protocol the bot installs (the same «protocol» run).
            install = getattr(services, "protocol_install", None)
            if install is not None and install.reinstallable(name):
                await safe_edit_message_text(
                    callback.message,
                    t("module_reinstall_offer", label=PROTOCOL_DISPLAY.get(name, name)),
                    reply_markup=module_reinstall_keyboard(name),
                )
                return
            await safe_callback_answer(callback, t("module_enable_blocked_uninstalled"), show_alert=True)
            return
        if name in _env_off(services):
            await _offer_env_on(callback, services, name)
            return
        label = PROTOCOL_DISPLAY.get(name, name)
        await safe_edit_message_text(
            callback.message,
            t("module_enable_confirm", label=label),
            reply_markup=module_enable_confirm_keyboard(name),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:module:enable:[a-z0-9]+:exec$"))
async def admin_module_enable_exec(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Execute protocol enable. Dangerous (TOTP): the backend starts serving and the
    firewall opens its ports."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        await safe_callback_answer(callback)
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-2]
        if name not in PROTOCOL_NAMES:
            await safe_callback_answer(callback)
            return
        if not await require_totp(callback, state, services, action="protocol_enable"):
            return
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    await safe_callback_answer(callback)
    try:
        label = PROTOCOL_DISPLAY.get(name, name)
        async with working(callback.message, t("module_enable_title", label=label), t("module_step_enable"),
                           handled=(Exception,)):
            firewall = await services.modules.enable_protocol(name, callback.from_user.id)
        modules = await services.modules.get_all()
        text = t("module_enabled_ok", label=label)
        if firewall is not None:
            key = "module_firewall_ok" if firewall.ok else "module_firewall_failed"
            text += "\n" + t(key, summary=h(say(firewall.summary)))
        text += await _relays_follow(services, name)
        await safe_edit_message_text(
            callback.message,
            text,
            reply_markup=_panel_markup(services, modules),
        )
    except Exception as exc:
        await _failed_after_answer(callback, services, exc, name, "enable")


async def _offer_env_on(callback: CallbackQuery, services: Services, name: str) -> None:
    """A protocol ``.env`` switches off: what «✅ Включить» does — a run of the wizard's
    «settings» mode (bot/handlers/admin_params.py), as in «⚙️ Параметры»."""
    label = PROTOCOL_DISPLAY.get(name, name)
    if getattr(getattr(services, "settings", None), f"{name}_enabled", False):
        # Hysteria2 is on, but has no host or SNI: the flag would change nothing.
        await safe_callback_answer(callback, t("module_env_no_address", label=label), show_alert=True)
        return
    await safe_callback_answer(callback)
    await safe_edit_message_text(
        callback.message, t("module_env_on_confirm", label=label, flag=code(PROTOCOL_FLAGS[name])),
        reply_markup=module_env_on_keyboard(name),
    )


@router.callback_query(F.data.regexp(r"^admin:module:envoff:[a-z0-9]+$"))
async def admin_module_env_off(callback: CallbackQuery, services: Services) -> None:
    """«Включить» next to a protocol that ``.env`` switches off."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-1]
        if name not in PROTOCOL_FLAGS:
            await safe_callback_answer(callback)
            return
        await _offer_env_on(callback, services, name)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── Removal from the server (protocol uninstall) ─────────────────────────────────
def _uninstall_title(name: str) -> str:
    return t("module_uninstall_plan_title", label=PROTOCOL_DISPLAY.get(name, name))


def _plan_markup(name: str, plan: UninstallPlan) -> InlineKeyboardMarkup:
    applicable = not plan.nothing_to_do and not plan.blocking
    return module_uninstall_plan_keyboard(name, plan.sha_prefix if applicable else None)


@router.callback_query(F.data.regexp(r"^admin:module:uninst:[a-z0-9]+$"))
async def admin_module_uninstall_plan(callback: CallbackQuery, services: Services) -> None:
    """Show the helper's plan for removing the protocol from the server."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None or callback.data is None:
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-1]
        uninstall = _uninstall(services)
        if name not in PROTOCOL_NAMES or uninstall is None:
            return
        async with working(callback.message, _uninstall_title(name), t("module_step_plan")):
            plan = await uninstall.plan(name, callback.from_user.id)
        await safe_edit_message_text(
            callback.message, uninstall_plan_text(plan), reply_markup=_plan_markup(name, plan)
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:module:uninst:[a-z0-9]+:x:[0-9a-f]{12}$"))
async def admin_module_uninstall_exec(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """Apply the plan the admin confirmed: purge, then the helper's removal.

    The callback is answered at once — the removal takes minutes and a late answer
    is rejected by Telegram — so every outcome, failures included, is written into
    the message itself rather than an alert. The stages run in it meanwhile.
    """
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        await safe_callback_answer(callback)
        return
    parts = callback.data.split(":")
    name, prefix = parts[3], parts[5]
    uninstall = _uninstall(services)
    if name not in PROTOCOL_NAMES or uninstall is None:
        await safe_callback_answer(callback)
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        # Dangerous: asks the TOTP code first when the superadmin has it enabled.
        if not await require_totp(callback, state, services, action="protocol_uninstall"):
            return
    except Exception as exc:
        await answer_callback_error(callback, exc)
        return
    sha = uninstall.resolve_sha(callback.from_user.id, name, prefix)
    if sha is None:
        await safe_callback_answer(callback, t("module_uninstall_plan_expired"), show_alert=True)
        return
    await safe_callback_answer(callback)
    steps = [("check", t("module_step_check")), ("purge", t("module_step_purge")), ("remove", t("module_step_remove"))]
    try:
        async with working(callback.message, _uninstall_title(name), steps, handled=(Exception,)) as view:
            report = await uninstall.apply(name, sha, callback.from_user.id, on_stage=view.stage)
    except PlanChangedError as exc:
        await safe_edit_message_text(
            callback.message,
            service_error_text(exc) + "\n\n" + uninstall_plan_text(exc.plan),
            reply_markup=_plan_markup(name, exc.plan),
        )
        return
    except ServiceError as exc:
        modules = await services.modules.get_all()
        await safe_edit_message_text(
            callback.message,
            service_error_text(exc),
            reply_markup=_panel_markup(
                services, modules, unfinished=frozenset({name}) if exc.key == "module_uninstall_helper_timeout" else frozenset()),
        )
        return
    except Exception:
        logger.exception("Protocol %s uninstall crashed", name)
        modules = await services.modules.get_all()
        await safe_edit_message_text(
            callback.message,
            t("internal_error"),
            reply_markup=_panel_markup(services, modules),
        )
        return
    modules = await services.modules.get_all()
    await safe_edit_message_text(
        callback.message,
        uninstall_report_text(report),
        reply_markup=_panel_markup(services, modules, unfinished=frozenset({name}) if report.rollback_errors else frozenset()),
    )


# ── Installing on the server («📦 Установить», docs/protocol-install.md) ─────────
@router.callback_query(F.data.regexp(r"^admin:module:install:[a-z0-9]+$"))
async def admin_module_install(callback: CallbackQuery, services: Services, state: FSMContext | None = None) -> None:
    """A run of the wizard's «protocol» mode: the helper's plan with the diff first, then
    «✅ Применить» (TOTP before both). The message becomes the run's screen."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        await safe_callback_answer(callback)
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-1]
        install = getattr(services, "protocol_install", None)
        wizard = services.wizard
        if name not in PROTOCOL_NAMES or install is None or wizard is None:
            await safe_callback_answer(callback)
            return
        if not install.installable(name):
            await safe_callback_answer(callback, t("install_not_offered"), show_alert=True)
            return
        active = await wizard.active()
        if active is not None:
            await safe_callback_answer(
                callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True
            )
            return
        if not await require_totp(callback, state, services, action="wizard_protocol"):
            return
        async with wizard.exclusive():
            run = await install.start(
                callback.from_user.id, name, chat_id=callback.message.chat.id, message_id=callback.message.message_id
            )
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            text, markup = run_view(run, await wizard.snapshot(run.id))
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(r"^admin:module:back:[a-z0-9]+$"))
async def admin_module_back(callback: CallbackQuery, services: Services) -> None:
    """«↩️ Вернуть»: the plan of putting a removed protocol back from its backup. «✅ Применить»
    under it is dangerous (wizard_protoback)."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return
    if callback.from_user is None or callback.message is None or callback.data is None:
        await safe_callback_answer(callback)
        return
    try:
        await require_superadmin(services, callback.from_user.id)
        name = callback.data.split(":")[-1]
        install, wizard = getattr(services, "protocol_install", None), services.wizard
        if name not in PROTOCOL_NAMES or install is None or wizard is None:
            await safe_callback_answer(callback)
            return
        active = await wizard.active()
        if active is not None:
            await safe_callback_answer(
                callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True
            )
            return
        async with wizard.exclusive():
            run = await install.start_back(
                callback.from_user.id, name, chat_id=callback.message.chat.id, message_id=callback.message.message_id
            )
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            text, markup = run_view(run, await wizard.snapshot(run.id))
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)
