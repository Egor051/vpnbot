"""«💾 Бэкап и восстановление» — the wizard's screen of the full backup (docs/backup-restore.md).

SUPERADMIN only. Both actions are dangerous (TOTP):

  «📥 Скачать полный бэкап»     a run of the read-only ``backup`` mode: root takes the full
                                 snapshot, the bot encrypts it with OFFSITE_BACKUP_ENCRYPTION_KEY
                                 and sends the file into THIS chat (services/full_backup.py)
  «♻️ Восстановить из бэкапа»   the next document is a full backup (≤ 20 MB — what a bot may
                                 download): decrypted with the configured key, else with the key
                                 the superadmin sends next — THAT message is deleted the moment
                                 it is read —, checked (format, version, every sha256, the bot,
                                 the schema), staged for root, and the ``restore`` run's plan
                                 starts on a message of its own; «✅ Применить» (TOTP again) runs it.
                                 An OLD offsite artifact (the database, the recovery bundle, the
                                 system bundle — each alone) is converted first
                                 (services/backup_legacy.py) and the message says what it restores

The admin panel's «💾 Бэкап и восстановление» (the «ops» section) opens this screen: the full
snapshot is the ONE backup (one file, one channel).
"""

from __future__ import annotations

import asyncio
import logging
from io import BytesIO
from typing import cast

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import input_prompt, nav
from bot.container import Services
from bot.fsm.states import RestoreStates
from bot.guards import require_superadmin
from bot.handlers.common import answer_callback_error, answer_message_error, service_error_text
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import ProgressMessage, working
from bot.totp_gate import require_totp, still_elevated
from bot.wizard_start import run_title, start_run
from bot.wizard_views import mode_title, run_view
from i18n import t
from models.dto import WizardRun
from services.errors import ServiceError
from services.full_backup import (
    MAX_DOCUMENT_BYTES,
    REGISTRY,
    FullBackupError,
    FullBackupService,
    SnapshotInfo,
    valid_key,
)
from services.notices import with_ok
from services.wizard import WizardService
from utils.display_time import when
from utils.formatting import code, h

router = Router()
logger = logging.getLogger(__name__)


def _service(services: Services) -> FullBackupService:
    svc = getattr(services, "full_backup", None)
    if svc is None:
        raise ServiceError("бэкап не подключён", key="bkp_unavailable")
    return cast(FullBackupService, svc)


def _wizard(services: Services) -> WizardService:
    if services.wizard is None:
        raise ServiceError("мастер не подключён", key="wizard_unavailable")
    return services.wizard


def _row(text: str, data: str) -> list[InlineKeyboardButton]:
    return [nav.button(text, data)]


def menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        _row(t("btn_bkp_download"), "bkp:download"),
        _row(t("btn_bkp_restore"), "bkp:restore"),
        _row(t("btn_wizard_back"), nav.way_out(nav.BACKUP)),
    ])


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[_row(t("btn_cert_cancel"), "bkp:menu")])


async def menu_text(services: Services) -> str:
    svc = _service(services)
    settings = services.settings
    lines = [t("bkp_title"), "", t("bkp_holds"), ""]
    lines.append(t("bkp_key_set") if valid_key(svc.key) else t("bkp_key_missing"))
    if svc.scheduled and svc.interval > 0 and valid_key(svc.key):
        lines.append(t("bkp_auto_on", hours=max(1, settings.offsite_backup_interval // 3600)))
    else:
        lines.append(t("bkp_auto_off"))
    lines.append(t("bkp_last", when=h(when(await svc.last_backup(), empty="—"))))
    lines += ["", t("bkp_restore_note")]
    return "\n".join(lines)


async def _guard(callback: CallbackQuery, services: Services) -> bool:
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    if callback.from_user is None or callback.message is None or callback.data is None:
        return False
    await require_superadmin(services, callback.from_user.id)
    return True


async def _guard_message(message: Message, services: Services) -> bool:
    if message.from_user is None:
        return False
    if not await ensure_private_message(message, t("admin_private_only_text")):
        return False
    await require_superadmin(services, message.from_user.id)
    return True


async def _already_running(callback: CallbackQuery, wizard: WizardService) -> bool:
    active = await wizard.active()
    if active is None:
        return False
    await safe_callback_answer(
        callback, t("wizard_already_running", id=active.id, mode=mode_title(active.mode)), show_alert=True
    )
    return True


@router.callback_query(F.data == "bkp:menu")
async def backup_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    try:
        if not await _guard(callback, services):
            return
        await state.clear()
        assert callback.from_user is not None
        _service(services).drop_held(callback.from_user.id)
        await safe_callback_answer(callback)
        await safe_edit_message_text(callback.message, await menu_text(services), reply_markup=menu_keyboard())
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «📥 Скачать полный бэкап» ──────────────────────────────────────────────────


@router.callback_query(F.data == "bkp:download")
async def backup_download(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """A run of the read-only «backup» mode on THIS message; the file comes when it succeeded."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.from_user is not None and callback.message is not None
        svc, wizard = _service(services), _wizard(services)
        if not valid_key(svc.key):
            await safe_callback_answer(callback, t("bkp_no_key_alert"), show_alert=True)
            return
        if await _already_running(callback, wizard):
            return
        if not await require_totp(callback, state, services, action="wizard_backup"):
            return
        async with wizard.exclusive():
            run = await svc.start_backup(
                callback.from_user.id, chat_id=callback.message.chat.id, message_id=callback.message.message_id
            )
            await safe_callback_answer(callback, t("wizard_started", id=run.id))
            text, markup = run_view(run, await wizard.snapshot(run.id))
            await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── «♻️ Восстановить из бэкапа» ───────────────────────────────────────────────


@router.callback_query(F.data == "bkp:restore")
async def restore_upload(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """TOTP first (the run is dangerous), then the prompt: the next document is the backup."""
    try:
        if not await _guard(callback, services):
            return
        assert callback.message is not None
        _service(services)
        if await _already_running(callback, _wizard(services)):
            return
        if not await require_totp(callback, state, services, action="wizard_restore"):
            return
        await state.set_state(RestoreStates.file)
        await safe_callback_answer(callback)
        await safe_edit_message_text(
            callback.message, t("bkp_restore_prompt", max=MAX_DOCUMENT_BYTES >> 20), reply_markup=cancel_keyboard()
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


def _restored_parts(info: SnapshotInfo) -> str:
    """What an old artifact restores, by registry entry and its path (the plan lists the files)."""
    paths = {key: path for key, path, _kind, _restore in REGISTRY}
    parts = [f"{code(key)} ({h(paths[key])})" for key in info.restores if key in paths]
    return ", ".join(parts) or t("bkp_legacy_nothing")


def legacy_text(info: SnapshotInfo) -> list[str]:
    """An old offsite artifact: what it restores, what it only keeps, what it leaves out."""
    created = h(when(info.created_at, empty="?"))
    if info.legacy == "db":
        lines = [t("bkp_legacy_db", created=created)]
    elif info.legacy == "recovery":
        lines = [t("bkp_legacy_recovery", created=created, what=_restored_parts(info))]
    else:
        lines = [t("bkp_legacy_system", created=created, what=_restored_parts(info), kept=info.kept)]
    lines.append(t("bkp_legacy_common"))
    if info.dropped:
        shown = ", ".join(info.dropped[:6]) + (" …" if len(info.dropped) > 6 else "")
        lines.append(t("bkp_legacy_dropped", paths=code(shown)))
    if info.bot_id is None:
        lines.append(t("bkp_legacy_no_bot_id"))
    return lines


def accepted_text(info: SnapshotInfo, actor: int) -> str:
    admins = sorted(info.superadmins)
    if info.legacy:
        lines = legacy_text(info)
        if info.has_db:
            lines.append(t("bkp_restore_db", schema=info.schema_version or "?", users=info.users, keys=info.keys,
                           relays=info.relays))
            lines.append(t("bkp_restore_admins", ids=code(", ".join(map(str, admins)) or "—")))
            lines.append(t("bkp_restore_you_admin") if actor in info.superadmins else t("bkp_restore_not_admin"))
        return "\n".join(lines)
    lines = [
        t("bkp_restore_accepted", created=h(when(info.created_at)), host=h(info.hostname or "?"), ip=h(info.ipv4 or "?")),
        t("bkp_restore_db", schema=info.schema_version or "?", users=info.users, keys=info.keys, relays=info.relays),
        t("bkp_restore_protocols", protocols=h(", ".join(info.protocols) or "—")),
        t("bkp_restore_admins", ids=code(", ".join(map(str, admins)) or "—")),
    ]
    lines.append(t("bkp_restore_you_admin") if actor in info.superadmins else t("bkp_restore_not_admin"))
    return "\n".join(lines)


def _restore_steps(*first: str) -> list[tuple[str, str]]:
    titles = {"download": t("wizard_step_download"), "check": t("bkp_step_check"), "launch": t("wizard_step_launch")}
    return [(key, titles[key]) for key in (*first, "check", "launch")]


async def _start(view: ProgressMessage, services: Services, actor: int, plain: bytes, info: SnapshotInfo) -> None:
    """The plaintext staged for root and the run's plan in *view*'s message."""
    svc = _service(services)
    view.start("launch")
    # Hashing and writing up to 14 MiB: off the event loop, as the decryption.
    digest = await asyncio.to_thread(svc.stage, plain)

    async def start(chat: int, message_id: int | None) -> WizardRun:
        return await svc.start_restore(actor, digest, chat_id=chat, message_id=message_id, info=info)

    if not await start_run(view, _wizard(services), start, cancel_keyboard(), before=accepted_text(info, actor) + "\n\n"):
        svc.discard_upload()


@router.message(RestoreStates.file)
async def restore_file_input(message: Message, state: FSMContext, services: Services, bot: Bot) -> None:
    """The backup: size checked before the download, decrypted and checked after it."""
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        actor = message.from_user.id
        if not await still_elevated(services, actor):
            await state.clear()
            await message.answer(t("relay_reauth"), reply_markup=cancel_keyboard())
            return
        document = message.document
        if document is None:
            await message.answer(t("bkp_restore_not_document"), reply_markup=cancel_keyboard())
            return
        if (document.file_size or 0) > MAX_DOCUMENT_BYTES:
            await message.answer(t("bkp_restore_too_big", max=MAX_DOCUMENT_BYTES >> 20), reply_markup=cancel_keyboard())
            return
        active = await _wizard(services).active()
        if active is not None:
            await state.clear()
            await message.answer(t("wizard_already_running", id=active.id, mode=h(mode_title(active.mode))),
                                 reply_markup=cancel_keyboard())
            return
        svc = _service(services)
        async with working(message, run_title("restore"), _restore_steps("download"), reply=True) as view:
            buffer = BytesIO()
            await bot.download(document, destination=buffer)
            blob = buffer.getvalue()
            view.start("check")
            try:
                # Fernet, gunzip, untar and every sha256 of up to 20 MiB: off the event loop.
                plain, info = await asyncio.to_thread(svc.open_upload, blob)
            except FullBackupError as exc:
                if exc.key in ("fbk_err_need_key", "fbk_err_decrypt", "fbk_err_key_format"):
                    # Not this host's key (a fresh install has none): the superadmin sends it.
                    svc.hold(actor, blob)
                    await state.set_state(RestoreStates.key)
                    await view.result(t("bkp_restore_need_key"), cancel_keyboard())
                    return
                await view.result(f"{h(service_error_text(exc))}\n{t('cert_try_again')}", cancel_keyboard())
                return
            await state.clear()
            await _start(view, services, actor, plain, info)
    except Exception as exc:
        await answer_message_error(message, exc)


@router.message(RestoreStates.key)
async def restore_key_input(message: Message, state: FSMContext, services: Services) -> None:
    """The key: the message goes away FIRST, whatever it holds — then the decryption."""
    raw = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        logger.warning("Restore: the message with the backup key could not be deleted — delete it by hand")
        input_prompt.keep(await message.answer(t("bkp_restore_key_delete_by_hand"), reply_markup=with_ok()))
    try:
        if not await _guard_message(message, services):
            return
        assert message.from_user is not None
        actor = message.from_user.id
        if not await still_elevated(services, actor):
            await state.clear()
            await message.answer(t("relay_reauth"), reply_markup=cancel_keyboard())
            return
        svc = _service(services)
        blob = svc.held(actor)
        if blob is None:
            await state.set_state(RestoreStates.file)
            await message.answer(t("bkp_restore_send_again"), reply_markup=cancel_keyboard())
            return
        async with working(message, run_title("restore"), _restore_steps(), reply=True) as view:
            try:
                plain, info = await asyncio.to_thread(svc.open_upload, blob, raw)
            except FullBackupError as exc:
                await view.result(f"{h(service_error_text(exc))}\n{t('bkp_restore_key_again')}", cancel_keyboard())
                return
            svc.drop_held(actor)
            await state.clear()
            await _start(view, services, actor, plain, info)
    except Exception as exc:
        await answer_message_error(message, exc)
