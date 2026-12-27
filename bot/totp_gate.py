"""The TOTP gate in front of dangerous actions (docs/wizard.md#totp).

A handler of a dangerous action calls :func:`require_totp` after its role check and
before it changes anything. When the superadmin has TOTP enabled and is not elevated
(a code typed in the last 5 minutes, services/totp.py), the gate asks for a code
instead and returns False: the handler stops. A correct code elevates the user and
turns the prompt into «▶️ Продолжить», whose callback data is the very button that
was pressed — so the action continues through its own handler, which this time
passes the gate. Without TOTP enabled the gate is open: the factor is opt-in.

The message with the code is deleted as soon as it is read.

A DIALOG (``keep_dialog=True``): a button that only exists inside an FSM dialog (the
announcement's «📤 Отправить» in its «confirming» state, with the message to send in
the state's data) cannot be resumed from a cleared state. Such a gate remembers the
dialog's state and puts it back — data and all — once the code is right (or the code
prompt is cancelled), so «▶️ Продолжить» lands in the same dialog it left.

A TYPED COMMAND (:func:`require_totp_message`, ``/warp_split_add …``): there is no
button to resume, so a correct code elevates the user and the prompt says to send the
command again (within the same 5 minutes).

A TYPED STEP (:func:`still_elevated`): a dialog whose dangerous start was gated checks
the elevation again when the typed value arrives — the value may come after the 5
minutes, and then the dialog is ended («Подтверждение TOTP истекло…»).

THE INVENTORY. Every staff handler (a superadmin's or a moderator's) is either gated —
it reaches :func:`require_totp`, :func:`require_totp_in_place`,
:func:`require_totp_message` or :func:`still_elevated` — or listed in
``bot/totp_policy.py`` with the reason it needs no code; tests/test_totp_policy.py
fails on a handler that is neither.

IN PLACE (:func:`require_totp_in_place`): one message, one confirmation. A screen whose
own job is to confirm (the plan of «⬆️ Обновить бота», «Обновить агент», «Убрать чужую
настройку входа») does not get a second message with a code prompt and a «▶️ Продолжить» after
it: the prompt goes into THAT message («введите код — он и есть подтверждение» and
«✖️ Отмена»), and a correct code starts the action right there through its resume
function (:func:`register_resume`, keyed by the button the code stands for). A wrong
code keeps the screen and adds the error; «✖️ Отмена» clears the gate.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    Chat,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
)

from bot import nav
from bot.container import Services
from bot.fsm.states import TotpStates
from bot.messages import safe_callback_answer, safe_edit_message_text
from i18n import t
from services.notices import with_ok

logger = logging.getLogger(__name__)

# Every action that asks for the code, with its i18n label. Adding an action here is
# not enough — its handler must call require_totp() — but every call names one of
# these, so the list is the inventory the docs (docs/wizard.md#totp) mirror.
DANGEROUS_ACTIONS: dict[str, str] = {
    "protocol_uninstall": "dangerous_protocol_uninstall",
    "protocol_disable": "dangerous_protocol_disable",
    "wizard_dump": "dangerous_wizard_dump",
    "wizard_update": "dangerous_wizard_update",
    # Every change of a relay (admin panel → «🛰 Relay», bot/handlers/admin_relays.py).
    "relay_edit": "dangerous_relay_edit",
    "relay_delete": "dangerous_relay_delete",
    "relay_delete_keys": "dangerous_relay_delete_keys",
    "relay_pair": "dangerous_relay_pair",
    "relay_connect": "dangerous_relay_connect",
    # The bot installs a relay itself: «✅ Установить» and what goes on after a stop.
    "relay_setup": "dangerous_relay_setup",
    "relay_update": "dangerous_relay_update",
    # «↩️ Откатить релиз»: the relay back to its previous release (the agent's `rollback`).
    "relay_rollback": "dangerous_relay_rollback",
    "relay_apply": "dangerous_relay_apply",
    "relay_detach": "dangerous_relay_detach",
    "relay_uninstall": "dangerous_relay_uninstall",
    # The relay's SSH port (bot/handlers/ssh_port.py): close the old port, keep it, move.
    "relay_ssh_port": "dangerous_relay_ssh_port",
    # «Довести relay до нормы» (bot/handlers/relay_hardening.py): the input filter on, SSH off 22.
    "relay_harden": "dangerous_relay_harden",
    # «🧹 Убрать чужую настройку входа» (bot/handlers/relay_sshd.py): a file of sshd_config.d to the attic.
    "relay_sshd_override": "dangerous_relay_sshd_override",
    # «⬆️ Обновить все серверы» (bot/handlers/admin_fleet.py): every server, one code for the run.
    "fleet_update": "dangerous_fleet_update",
    # «🛟 Следить за main» (bot/handlers/relay_watch.py): the rescue bot's token on that relay, or off it.
    "relay_watch": "dangerous_relay_watch",
    # «🗑 Убрать из конфига» (bot/handlers/backend_buttons.py): a client no key owns, out of Xray or AWG.
    "backend_unknown_remove": "dangerous_backend_unknown_remove",
    # «🔑 Добавить мой SSH-ключ» (bot/handlers/admin_relays.py): a shell key into root's
    # authorized_keys on a relay — on one, or on every relay at once.
    "relay_ssh_key": "dangerous_relay_ssh_key",
    # «🔁 Перезагрузка по расписанию» (bot/handlers/admin_relays.py): the time a relay
    # reboots — one relay's offset, or every relay's at once («Авто для всех relay»).
    "relay_reboot": "dangerous_relay_reboot",
    # «📣 Разослать новую ссылку прокси» (bot/handlers/admin_fallback.py): a broadcast to proxy users.
    "fallback_proxy_notice": "dangerous_fallback_proxy_notice",
    # «🛡 Отказоустойчивость» (bot/handlers/admin_resilience.py): the switch, where a relay
    # stands, the thresholds, the drill, SOCKS5 and the subscription's second URL through them.
    "relay_failover": "dangerous_relay_failover",
    # The DNS names the bot switches (bot/handlers/admin_fallback.py): the switch by hand, the origin,
    # the DNS API token and the settings the switch writes.
    "fallback_switch": "dangerous_fallback_switch",
    "fallback_origin": "dangerous_fallback_origin",
    "fallback_token": "dangerous_fallback_token",
    "fallback_settings": "dangerous_fallback_settings",
    # «🔐 Сертификат и DNS» (bot/handlers/admin_cert.py): a run of the wizard's «cert»
    # mode (issue / renew / adopt / deploy) and the bot's ONE Cloudflare token.
    "wizard_cert": "dangerous_wizard_cert",
    # «📦 Установить» (bot/handlers/admin_modules.py): a run of the wizard's «protocol» mode.
    "wizard_protocol": "dangerous_wizard_protocol",
    # «🧭 Маршрутизация» (bot/handlers/admin_routing.py): what the subscriptions tell the client apps.
    "routing": "dangerous_routing",
    # «🌐 Сайт» (bot/handlers/admin_site.py): a run of the wizard's «site» mode — an
    # uploaded archive or a kept version on the decoy site.
    "wizard_site": "dangerous_wizard_site",
    # «🌐 Смена IP» (bot/handlers/admin_ipchange.py): a run of the wizard's «ipchange» mode
    # (and accepting a moved address as the expected one), direct links on a DNS name, and
    # «обновите ключ» to the owners of standalone keys.
    "wizard_ipchange": "dangerous_wizard_ipchange",
    "links_to_name": "dangerous_links_to_name",
    # «⚙️ Параметры» (bot/handlers/admin_params.py): the run of the draft, a protocol's *_ENABLED.
    "wizard_settings": "dangerous_wizard_settings",
    # «🔗 All-in-One» (bot/handlers/admin_bundles.py): «✅ Применить» under the plan of switching the
    # subscription on, and switching it off.
    "wizard_subscription": "dangerous_wizard_subscription",
    # «⚠️ Что разошлось» (bot/handlers/admin_drift.py): «✅ Применить» under the plan of
    # «🔧 Привести», and the update that leaves the shown findings as they are.
    "wizard_drift": "dangerous_wizard_drift",
    "drift_keep": "dangerous_drift_keep",
    # «🔧 Починить» (bot/handlers/admin_repair.py): «✅ Применить» under the plan of a repair.
    "wizard_repair": "dangerous_wizard_repair",
    # «↩️ Вернуть» a removed protocol (docs/protocol-uninstall.md).
    "wizard_protoback": "dangerous_wizard_protoback",
    # «🛟 Бот-спасатель» (bot/handlers/admin_rescue.py): whose bot may restart this one and roll
    # it back — the token, and switching it off.
    "rescue_change": "dangerous_rescue_change",
    "ipc_notice": "dangerous_ipc_notice",
    # «🌐 Смена домена» (bot/handlers/admin_domain.py): a run of the wizard's «domain» mode
    # (its plan and «✅ Применить»), «🏁 Завершить» (after its own confirmation with the
    # counter), and «обновите ключ» to the owners of keys with the old SNI.
    "wizard_domain": "dangerous_wizard_domain",
    "domain_finish": "dangerous_domain_finish",
    "domain_notice": "dangerous_domain_notice",
    # «💾 Бэкап и восстановление» (bot/handlers/admin_backup.py): the full snapshot into the chat
    # (every secret of the host off the box), and a restore — the upload and «✅ Применить».
    "wizard_backup": "dangerous_wizard_backup",
    "wizard_restore": "dangerous_wizard_restore",
    # «↩️ Откатить версию» (bot/handlers/admin_wizard.py): the list, the backup picked and
    # «✅ Применить» (the bot is stopped; a lower schema takes the DB back to the backup).
    "wizard_rollback": "dangerous_wizard_rollback",
    # «🔑 Ротация REALITY» (bot/handlers/admin_rotation.py): a rotation's plan, the end of its
    # grace and «✅ Применить»; «обновите ключ» to the owners of links imported by hand.
    "wizard_reality": "dangerous_wizard_reality",
    "reality_notice": "dangerous_reality_notice",
    # «🚨 Компрометация»: the run of the ticked secrets and the ONE broadcast after it.
    "wizard_compromise": "dangerous_wizard_compromise",
    "compromise_notice": "dangerous_compromise_notice",
    # «⬆️ Xray / Hysteria2»: the update of a core (its plan downloads the release, «✅ Применить» swaps).
    "wizard_core": "dangerous_wizard_core",
    # «📦 Пакеты» (bot/handlers/admin_packages.py): the main server's run (its plan and
    # «✅ Применить»), a relay's upgrade (one or every relay), and the mode / the window —
    # «авто security» installs without asking.
    "wizard_packages": "dangerous_wizard_packages",
    "packages_relay": "dangerous_packages_relay",
    "packages_settings": "dangerous_packages_settings",
    "packages_security": "dangerous_packages_security",
    # «🔁 Безопасный ребут»: the gate's plan and «✅ Применить» (the host reboots).
    "wizard_reboot": "dangerous_wizard_reboot",
    # «🧭 Первичная настройка» (bot/handlers/first_setup.py): its one confirmation (cert, installs, UFW).
    "first_setup": "dangerous_first_setup",
    "dns_token": "dangerous_dns_token",
    # «🌐 DNS-записи» (bot/handlers/admin_dns.py): «✅ Применить» of a record's plan.
    "dns_record": "dangerous_dns_record",
    # «📦 Модули» → «Включить» (bot/handlers/admin_modules.py): the backend starts serving
    # and the firewall opens its ports.
    "protocol_enable": "dangerous_protocol_enable",
    # «🌐 WARP» (bot/handlers/admin_warp.py): the split routes on / off / re-run, the
    # kill-switch, and the tunnel's config (upload, replace, delete — where traffic exits).
    "warp_routes": "dangerous_warp_routes",
    "warp_killswitch": "dangerous_warp_killswitch",
    "warp_config": "dangerous_warp_config",
    # The split list and its sources (admin_warp_split*.py, /warp_split_add|del|reload):
    # which prefixes go out through WARP.
    "warp_split": "dangerous_warp_split",
    # «🛠 Обслуживание» (bot/handlers/admin_maintenance.py): on (with its broadcast) and off.
    "maintenance": "dangerous_maintenance",
    # «📣 Рассылка» (bot/handlers/admin.py): send now, schedule, resume / retry a batch.
    "broadcast": "dangerous_broadcast",
    # A user's role (bot/handlers/admin.py): the moderator role given or taken; a block
    # (every key of the user revoked) and an unblock. A moderator, who has no TOTP,
    # passes the gate; a superadmin with TOTP is asked.
    "user_role": "dangerous_user_role",
    "user_block": "dangerous_user_block",
    # «🧩 All-in-One» (bot/handlers/admin_bundles.py): the bulk run over every subscription.
    "bundles_reconcile": "dangerous_bundles_reconcile",
    "key_templates_apply": "dangerous_key_templates_apply",
    # «🖥 Серверы» (bot/handlers/admin_servers.py): what is handed out; closing a server.
    "server_rules": "dangerous_server_rules",
    "server_close": "dangerous_server_close",
    # «Подтвердить» under the MAIN server's SSH-port migration (bot/handlers/ssh_port.py)
    # and under a UFW dead-man change (bot/handlers/ufw.py): the confirmation disarms the
    # dead-man and makes the change permanent.
    "ssh_port_confirm": "dangerous_ssh_port_confirm",
    "ufw_confirm": "dangerous_ufw_confirm",
}

RESUME_KEY = "totp_resume"
ACTION_KEY = "totp_action"
PROMPT_KEY = "totp_prompt_id"
# In place: the screen the code is asked on (its text, kept on a wrong code) and where
# «✖️ Отмена» leads back to.
IN_PLACE_KEY = "totp_in_place"
SCREEN_KEY = "totp_screen"
BACK_KEY = "totp_back"
UNDO_DATA = "sec:gate:undo"
# keep_dialog: the FSM state the gate replaced, put back after the code.
DIALOG_KEY = "totp_dialog"
# A typed command was gated: after the code, «send the command again».
REPEAT_KEY = "totp_repeat"
GATE_KEYS = (RESUME_KEY, ACTION_KEY, PROMPT_KEY, IN_PLACE_KEY, SCREEN_KEY, BACK_KEY, DIALOG_KEY, REPEAT_KEY)


@dataclass(frozen=True, slots=True)
class Resume:
    """What a resume function gets: the screen (the message the code was asked on,
    bound to the bot), who typed the code, and the button it stands for."""

    message: Message
    user: User
    state: FSMContext
    services: Services
    bot: Bot
    data: str


ResumeFn = Callable[[Resume], Awaitable[None]]
EditFn = Callable[..., Awaitable[bool]]
_RESUMERS: list[tuple[re.Pattern[str], ResumeFn]] = []


def register_resume(pattern: str) -> Callable[[ResumeFn], ResumeFn]:
    """The action an in-place code starts for a button whose data fully matches *pattern*."""

    def wrap(fn: ResumeFn) -> ResumeFn:
        _RESUMERS.append((re.compile(pattern), fn))
        return fn

    return wrap


def resumer_for(data: str) -> ResumeFn | None:
    for pattern, fn in _RESUMERS:
        if pattern.fullmatch(data):
            return fn
    return None


def screen_message(bot: Bot, chat_id: int, message_id: int) -> Message:
    """The screen a code was asked on, as a Message the edit helpers can use."""
    message = Message(
        message_id=message_id, date=datetime.now(timezone.utc), chat=Chat(id=chat_id, type="private"),
    )
    return message.as_(bot)


def in_place_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t("btn_gate_cancel"), callback_data=UNDO_DATA)]])


async def code_required(services: Services, user_id: int) -> bool:
    """The code would be asked now (TOTP on, not elevated)."""
    totp = getattr(services, "totp", None)
    if totp is None:
        return False
    return bool(await totp.is_enabled(user_id)) and not totp.is_elevated(user_id)


async def still_elevated(services: Services, user_id: int) -> bool:
    """A typed step of a dangerous action: TOTP (when on) must still be fresh."""
    return not await code_required(services, user_id)


async def restore_dialog(state: FSMContext, data: dict[str, object]) -> bool:
    """After the code (or its cancel): the dialog a ``keep_dialog`` gate replaced comes
    back — its state and its data without the gate's keys. False: there was none."""
    dialog = data.get(DIALOG_KEY)
    if not isinstance(dialog, str) or not dialog:
        return False
    await state.set_data({k: v for k, v in data.items() if k not in GATE_KEYS})
    await state.set_state(dialog)
    return True


async def _start_gate(state: FSMContext, gate: dict[str, object]) -> None:
    """Store a new gate's keys on a clean slate.

    update_data() merged them into the data of a gate left unfinished (its prompt
    abandoned, the state still TotpStates.gate_code): an old IN_PLACE / SCREEN /
    BACK / REPEAT / DIALOG then steered the new gate — a correct code resumed the
    wrong way or showed the screen of the earlier action. The dialog's own data
    (anything but the gate keys) is kept.
    """
    kept = {k: v for k, v in (await state.get_data()).items() if k not in GATE_KEYS}
    await state.set_data({**kept, **gate})


async def require_totp_in_place(
    callback: CallbackQuery, state: FSMContext | None, services: Services, *,
    action: str, screen: str, resume: str, back: str, edit: EditFn | None = None,
) -> bool:
    """True: go on (no code needed). False: THIS message now shows *screen* with the
    code prompt and «✖️ Отмена»; a correct code runs the resume function of *resume*
    on this message (the code is the confirmation). *back*: where «✖️ Отмена» leads;
    *edit*: the caller's edit helper (default :func:`bot.messages.safe_edit_message_text`)."""
    if action not in DANGEROUS_ACTIONS:
        raise ValueError(f"unknown dangerous action {action!r}")
    if callback.from_user is None or not await code_required(services, callback.from_user.id):
        return True
    if state is None or callback.message is None or isinstance(callback.message, InaccessibleMessage):
        await safe_callback_answer(callback, t("totp_gate_required"), show_alert=True)
        return False
    await state.set_state(TotpStates.gate_code)
    # *back* keeps the screen's origin (bot/nav.py); *resume* is a resumer's key, and
    # the resumer runs with the origin the code's step carries.
    await _start_gate(state, {
        RESUME_KEY: resume, ACTION_KEY: action, PROMPT_KEY: callback.message.message_id,
        IN_PLACE_KEY: True, SCREEN_KEY: screen, BACK_KEY: nav.cb(back),
    })
    await safe_callback_answer(callback, t("totp_gate_required"))
    text = screen + "\n\n" + t("totp_gate_in_place", action=t(DANGEROUS_ACTIONS[action]))
    await (edit or safe_edit_message_text)(callback.message, text, reply_markup=in_place_keyboard())
    return False


def gate_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t("btn_cancel"), callback_data="sec:gate:cancel")]])


def resume_keyboard(resume: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t("btn_totp_continue"), callback_data=resume)]])


async def require_totp(
    callback: CallbackQuery, state: FSMContext | None, services: Services, *, action: str,
    keep_dialog: bool = False, resume: str | None = None,
) -> bool:
    """True: go on. False: a code prompt was shown instead; the handler must stop.

    Fails closed: when the code is required but cannot be asked (no FSM context, no
    message to answer under), the action is refused with an alert. *keep_dialog*: the
    button lives in an FSM dialog — its state comes back after the code (see above).
    *resume*: the data of «▶️ Продолжить», when the pressed button's own is not enough
    (bot/decision_card.py: which message the button stood under).
    """
    if action not in DANGEROUS_ACTIONS:
        raise ValueError(f"unknown dangerous action {action!r}")
    totp = getattr(services, "totp", None)
    if totp is None or callback.from_user is None:
        return True
    user_id = callback.from_user.id
    if not await totp.is_enabled(user_id) or totp.is_elevated(user_id):
        return True
    if state is None or callback.message is None or callback.data is None:
        await safe_callback_answer(callback, t("totp_gate_required"), show_alert=True)
        return False
    dialog = await state.get_state() if keep_dialog else None
    await state.set_state(TotpStates.gate_code)
    prompt = await callback.message.answer(
        t("totp_gate_prompt", action=t(DANGEROUS_ACTIONS[action])), reply_markup=gate_cancel_keyboard()
    )
    # «▶️ Продолжить» is the very button that was pressed — with the origin it carried
    # (bot/nav.py strips it before the handler sees the data).
    data: dict[str, object] = {RESUME_KEY: nav.cb(resume or callback.data), ACTION_KEY: action, PROMPT_KEY: prompt.message_id}
    if dialog and dialog != TotpStates.gate_code.state:
        data[DIALOG_KEY] = dialog
    await _start_gate(state, data)
    await safe_callback_answer(callback, t("totp_gate_required"))
    return False


async def require_totp_message(
    message: Message, state: FSMContext | None, services: Services, *, action: str
) -> bool:
    """A typed command (``/warp_split_add …``). True: go on. False: the code is asked
    instead; after a correct one the prompt says to send the command again — there is
    no button to resume. Fails closed without an FSM context."""
    if action not in DANGEROUS_ACTIONS:
        raise ValueError(f"unknown dangerous action {action!r}")
    if message.from_user is None or not await code_required(services, message.from_user.id):
        return True
    if state is None:
        await message.answer(t("totp_gate_required"), reply_markup=with_ok())
        return False
    await state.set_state(TotpStates.gate_code)
    prompt = await message.answer(
        t("totp_gate_prompt", action=t(DANGEROUS_ACTIONS[action])), reply_markup=gate_cancel_keyboard()
    )
    await _start_gate(state, {RESUME_KEY: None, ACTION_KEY: action, PROMPT_KEY: prompt.message_id, REPEAT_KEY: True})
    return False


async def delete_quietly(message: Message) -> None:
    try:
        await message.delete()
    except Exception:
        logger.debug("could not delete message %s", message.message_id, exc_info=True)
