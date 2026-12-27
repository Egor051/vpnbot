"""«Добавить relay»: the bot installs it itself (services/relay_setup.py, bot/relay_setup_views.py,
docs/relay.md «The bot installs a relay»).

* ``rset:loc:<internal|external>`` / ``rset:way:<password|key|console>`` — the last two questions of the
  dialog bot/handlers/admin_relays.py begins; the console's line is its own way, as before;
* ``rset:open`` — the installation that is not over, wherever it is: a question, the run, a stop;
* ``rset:<id>:addr`` · ``again`` · ``port:<n>`` — the address; ``look`` · ``ok:<tag>`` — its host key;
  ``pw`` — the password; ``go`` — «✅ Установить», the ONE confirmation (TOTP ``relay_setup``);
* after a stop: ``on`` the same step again · ``ufw`` the same without ufw · ``re:<way>`` from the address on ·
  ``con`` the console's line instead · ``log`` · ``end``;
* under the report: ``dns`` the A record · ``kl`` key-only login.

The password never enters the FSM: the message is deleted and the text goes straight to the service.
SUPERADMIN only, every handler checks it.
"""

from __future__ import annotations

import contextlib
import logging
from typing import cast

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardMarkup, Message

from bot import input_prompt
from bot.container import Services
from bot.fsm.states import AdminRelayStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.keyboards.admin_relays import pairing_keyboard, relay_cancel_keyboard
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import working
from bot.relay_access_views import access_text
from bot.relay_setup_notifier import TYPED
from bot.relay_setup_views import access_keyboard, question, run_keyboard, run_view, title_of, way_screen
from bot.relays import pairing_text
from bot.totp_gate import require_totp, resume_keyboard, still_elevated
from i18n import t
from services import relay_setup as rs
from services.errors import InvalidOperation, ServiceError
from services.notices import with_ok
from services.relay_access import AccessReport
from services.relay_operator_keys import parse_operator_key, refusal_reason
from services.relay_setup import RelaySetup, Setup
from utils.formatting import h
from utils.redact import redact_text

router = Router()
logger = logging.getLogger(__name__)
_ID = r"^rset:\d{1,9}"
# The stages the service draws itself, in the run's own message.
_RUNS = frozenset({rs.RUN, rs.STOPPED, rs.DONE, rs.ENDED})


def _service(services: Services) -> RelaySetup:
    if services.relay_setup is None:
        raise ServiceError("нет службы установки relay", key="relay_agent_unavailable")
    return services.relay_setup


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _guard_message(message: Message, services: Services) -> bool:
    if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
        return False
    await require_superadmin(services, message.from_user.id)
    return True


def _parts(callback: CallbackQuery) -> list[str]:
    return str(callback.data).split(":")


def _place(callback: CallbackQuery) -> rs.Place:
    message = cast(Message, callback.message)
    return message.chat.id, message.message_id


async def _ask(message: Message, state: FSMContext, services: Services, setup: Setup, *, edit: bool) -> None:
    """The question of a stage before the run; a typed one waits for its answer."""
    await state.clear()
    service = _service(services)
    text, markup = question(setup, service.public_key(), await service.plan_keys(setup.actor) if setup.stage == rs.PLAN else ())
    typed = TYPED.get(setup.stage)
    if typed is not None:
        await state.set_state(typed)
        await state.update_data(relay_setup=setup.id)
    if edit:
        await safe_edit_message_text(message, text, reply_markup=markup)
    else:
        await message.answer(text, reply_markup=markup)


async def _present(callback: CallbackQuery, state: FSMContext, services: Services, setup: Setup) -> None:
    if setup.stage in _RUNS:
        await state.clear()
        await _service(services).watch(callback.from_user.id, _place(callback))
    else:
        await _ask(cast(Message, callback.message), state, services, setup, edit=True)


# ── the dialog's last questions ──────────────────────────────────────────────
@router.callback_query(AdminRelayStates.add_location, F.data.regexp(r"^rset:loc:(internal|external)$"))
async def setup_location(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        draft = dict((await state.get_data()).get("relay_draft") or {})
        draft["location"] = _parts(callback)[2]
        await state.update_data(relay_draft=draft)
        await state.set_state(AdminRelayStates.add_way)
        await safe_callback_answer(callback)
        text, markup = way_screen(str(draft.get("name") or ""))
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(AdminRelayStates.add_way, F.data.regexp(r"^rset:way:(password|key|console)$"))
async def setup_way(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        actor, way = callback.from_user.id, _parts(callback)[2]
        if not await require_totp(callback, state, services, action="relay_pair", keep_dialog=True):
            return
        draft = {str(k): str(v) for k, v in dict((await state.get_data()).get("relay_draft") or {}).items()}
        service = _service(services)
        if way == "console":
            issued = await services.relays.issue_new(actor, name=draft["name"], host=draft["host"], target_host=draft["target"])
            await service.stands(issued.pairing.id, draft["location"])
            await state.clear()
            await safe_callback_answer(callback)
            await safe_edit_message_text(callback.message, pairing_text(issued), reply_markup=pairing_keyboard(issued.pairing))
            return
        setup = await service.begin(actor, name=draft["name"], host=draft["host"], target=draft["target"], location=draft["location"], way=way)
        await safe_callback_answer(callback)
        await _ask(cast(Message, callback.message), state, services, setup, edit=True)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data == "rset:open")
async def setup_open(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        setup = await _service(services).setup()
        if setup is None:
            await safe_callback_answer(callback, t("rsetup_err_stale"), show_alert=True)
            return
        # Its answer is a key that gets into every relay: asked for with the code, like «🔑 Добавить мой SSH-ключ».
        if setup.stage == rs.OPERATOR and not await require_totp(callback, state, services, action="relay_ssh_key"):
            return
        await safe_callback_answer(callback)
        await _present(callback, state, services, setup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the address and the host key ─────────────────────────────────────────────
async def _reach(message: Message, state: FSMContext, services: Services, actor: int, setup_id: int, address: str, *, reply: bool) -> None:
    """Who gets to *address*, then its host key. *reply*: the admin typed it."""
    service = _service(services)
    setup = await service.setup()
    title = title_of(setup) if setup is not None else t("relay_connect_title")
    stages = [(key, t(f"relay_work_{key}")) for key in ("main", "relays", "host_key")]
    report: AccessReport | None = None
    async with working(message, title, stages, reply=reply) as view:
        try:
            report = await service.address(actor, setup_id, address, on_stage=view.stage)
            setup = await service.setup()
            assert setup is not None
            if report.way is None:
                await view.result(access_text(report), access_keyboard(setup, report))
                return
            if setup.stage == rs.HOST_KEY:
                view.stage("host_key")
                setup = await service.look(actor, setup_id)
        except ServiceError as exc:
            retry = question(setup, _service(services).public_key())[1] if setup is not None and setup.stage == rs.HOST_KEY else (
                relay_cancel_keyboard(f"rset:{setup_id}:end"))
            await view.result(f"{title}\n\n{h(service_error_text(exc))}", retry)
            return
        text, markup = question(setup, _service(services).public_key())
        await state.clear()
        if (typed := TYPED.get(setup.stage)) is not None:
            await state.set_state(typed)
            await state.update_data(relay_setup=setup.id)
        await view.result(text, markup)


async def _typed_for(message: Message, state: FSMContext) -> int:
    return int((await state.get_data()).get("relay_setup") or 0)


@router.message(AdminRelayStates.setup_address)
async def setup_address(message: Message, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        await _reach(message, state, services, message.from_user.id, await _typed_for(message, state), message.text or "", reply=True)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(_ID + r":(again|port:\d{1,5})$"))
async def setup_address_again(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        parts, setup = _parts(callback), await _service(services).setup()
        await safe_callback_answer(callback)
        if setup is None or not setup.ssh_host:
            return
        port = parts[3] if len(parts) > 3 else setup.ssh_port
        await _reach(cast(Message, callback.message), state, services, callback.from_user.id, int(parts[1]), f"{setup.ssh_host}:{port}",
                     reply=False)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_ID + r":addr$"))
async def setup_address_other(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        setup = await _service(services).setup()
        await safe_callback_answer(callback)
        if setup is not None and setup.id == int(_parts(callback)[1]):
            await _present(callback, state, services, setup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _look(message: Message, state: FSMContext, services: Services, actor: int, setup: Setup, *, reply: bool) -> None:
    async with working(message, title_of(setup), t("relay_work_host_key"), reply=reply) as view:
        try:
            setup = await _service(services).look(actor, setup.id)
        except ServiceError as exc:
            await view.result(f"{title_of(setup)}\n\n{h(service_error_text(exc))}", question(setup, "")[1])
            return
        await state.clear()
        await view.result(*question(setup, ""))


@router.callback_query(F.data.regexp(_ID + r":look$"))
async def setup_look(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        setup = await _service(services).setup()
        await safe_callback_answer(callback)
        if setup is not None and setup.id == int(_parts(callback)[1]) and setup.stage == rs.HOST_KEY:
            await _look(cast(Message, callback.message), state, services, callback.from_user.id, setup, reply=False)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(AdminRelayStates.setup_key)
async def setup_operator_key(message: Message, state: FSMContext, services: Services) -> None:
    """The owner's own key, before the installation: without it password login must stay open. It is
    kept for every later relay too, so the code of the dialog's start must still be fresh."""
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        actor, setup_id = message.from_user.id, await _typed_for(message, state)
        try:
            key = parse_operator_key(message.text or "")
            if not await still_elevated(services, actor):
                await state.clear()
                await message.answer(t("relay_reauth"), reply_markup=resume_keyboard("rset:open"))
                return
            setup = await _service(services).operator_key(actor, setup_id, key)
        except InvalidOperation as exc:
            if refusal_reason(exc) == "private":
                with contextlib.suppress(Exception):
                    await message.delete()
            await message.answer(f"{h(service_error_text(exc))}\n{t('relay_try_again')}", reply_markup=relay_cancel_keyboard(f"rset:{setup_id}:end"))
            return
        await state.clear()
        await _look(message, state, services, actor, setup, reply=True)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data.regexp(_ID + r":ok:[0-9a-f]{16}$"))
async def setup_trust(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        _, setup_id, _, tag = _parts(callback)
        setup = await _service(services).trust(callback.from_user.id, int(setup_id), tag)
        await safe_callback_answer(callback)
        await _present(callback, state, services, setup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the password ─────────────────────────────────────────────────────────────
@router.message(AdminRelayStates.setup_password)
async def setup_password(message: Message, state: FSMContext, services: Services) -> None:
    """Off the chat first, whatever comes of it. Then into the service's memory, nowhere else."""
    raw = message.text or ""
    try:
        await message.delete()
    except Exception:
        logger.warning("Relay setup: the message with the password could not be deleted — delete it by hand")
        input_prompt.keep(await message.answer(t("rsetup_password_by_hand"), reply_markup=with_ok()))
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        actor, setup_id = message.from_user.id, await _typed_for(message, state)
        # Another try of a confirmed run goes on at once while the code is fresh; the plan asks otherwise.
        go = await still_elevated(services, actor)
        try:
            setup = await _service(services).password(actor, setup_id, raw, (message.chat.id, None), go=go)
        except InvalidOperation as exc:
            await message.answer(f"{h(service_error_text(exc))}\n{t('relay_try_again')}", reply_markup=relay_cancel_keyboard(f"rset:{setup_id}:end"))
            return
        await state.clear()
        if setup.stage not in _RUNS:
            await _ask(message, state, services, setup, edit=False)
    except Exception as exc:
        await answer_message_error(message, exc)


# ── the run and its stops ────────────────────────────────────────────────────
@router.callback_query(F.data.regexp(_ID + r":(go:[0-9a-f]{16}|on|ufw|pw|re:(password|key))$"))
async def setup_run(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✅ Установить» and every button that goes on after a stop."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_setup"):
            return
        actor, service, parts = callback.from_user.id, _service(services), _parts(callback)
        setup_id, what, at = int(parts[1]), parts[2], _place(callback)
        if what == "go":
            try:
                setup = await service.start(actor, setup_id, at, parts[3])
            except rs.SetupError as exc:
                if exc.key != "rsetup_err_plan":
                    raise
                await safe_callback_answer(callback, service_error_text(exc), show_alert=True)
                changed = await service.setup()
                assert changed is not None
                await _present(callback, state, services, changed)
                return
        elif what == "pw":
            setup = await service.another_password(actor, setup_id)
        elif what == "re":
            setup = await service.restart(actor, setup_id, parts[3])
        else:
            setup = await service.go_on(actor, setup_id, at, ufw_off=what == "ufw")
        await safe_callback_answer(callback)
        if setup.stage not in _RUNS:
            await _present(callback, state, services, setup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_ID + r":con$"))
async def setup_console(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """The console's line instead: this installation ends, the pairing code of the other way begins."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_pair"):
            return
        actor, service = callback.from_user.id, _service(services)
        await safe_callback_answer(callback)
        async with working(callback.message, t("relay_connect_title"), t("rsetup_work_end")):
            setup = await service.end(actor, int(_parts(callback)[1]))
            if setup.stage == rs.STOPPED:
                text, markup = _final(setup)
                await safe_edit_message_text(callback.message, text, reply_markup=markup)
                return
            issued = await services.relays.issue_new(actor, name=setup.name, host=setup.host, target_host=setup.target)
            await service.stands(issued.pairing.id, setup.location)
        await state.clear()
        await safe_edit_message_text(callback.message, pairing_text(issued), reply_markup=pairing_keyboard(issued.pairing))
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _final(setup: Setup, notice: str = "") -> tuple[str, InlineKeyboardMarkup]:
    title, _, footer = run_view(setup)
    return "\n\n".join(part for part in (title, notice, footer) if part), run_keyboard(setup)


@router.callback_query(F.data.regexp(_ID + r":end(:any)?$"))
async def setup_end(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«⏹ Закончить»; «⏹ Закончить без ufw» leaves the server without its firewall, for good: with the code."""
    try:
        if not await _guard(callback, services):
            return
        service, setup_id, anyway = _service(services), int(_parts(callback)[1]), _parts(callback)[-1] == "any"
        if anyway and not await require_totp(callback, state, services, action="relay_setup"):
            return
        await state.clear()
        setup = await service.setup()
        await safe_callback_answer(callback)
        async with working(callback.message, title_of(setup) if setup is not None else t("relay_connect_title"), t("rsetup_work_end")):
            setup = await service.end(callback.from_user.id, setup_id, anyway=anyway)
        text, markup = _final(setup)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.regexp(_ID + r":log$"))
async def setup_log(callback: CallbackQuery, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        service = _service(services)
        setup = await service.setup()
        name = setup.name if setup is not None else ""
        async with working(callback.message, t("rsetup_title", name=h(name)), t("rsetup_work_log"), reply=True) as view:
            text = await service.log(callback.from_user.id, int(_parts(callback)[1]))
        await view.withdraw()
        await safe_callback_answer(callback)
        await cast(Message, callback.message).answer_document(
            BufferedInputFile(redact_text(text).encode("utf-8"), filename=f"relay-{name}-install.log"), caption=t("rsetup_log_caption", name=h(name)))
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── under the report ─────────────────────────────────────────────────────────
@router.callback_query(F.data.regexp(_ID + r":(dns|kl)$"))
async def setup_finish(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«🌐 Исправить A-запись», «🔒 Закрыть вход по паролю»."""
    try:
        if not await _guard(callback, services):
            return
        if not await require_totp(callback, state, services, action="relay_setup"):
            return
        actor, service, (_, raw_id, what) = callback.from_user.id, _service(services), _parts(callback)
        setup = await service.setup()
        await safe_callback_answer(callback)
        title = title_of(setup) if setup is not None else t("relay_connect_title")
        async with working(callback.message, title, t("rsetup_work_name") if what == "dns" else t("rsetup_work_keyonly")):
            if what == "dns":
                setup = await service.fix_name(actor, int(raw_id))
                notice = t("rsetup_name_fixed", host=h(setup.host), ip=h(setup.ip))
            else:
                setup = await service.close_password(actor, int(raw_id))
                notice = "" if "keyonly" in setup.failed else t("rsetup_keyonly_done")
        text, markup = _final(setup, notice)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)
