"""What the screens of «🧩 Мини-апп» say, and the messages the wait for an own domain writes
(docs/miniapp.md)."""

from __future__ import annotations

from typing import Any

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.types import InaccessibleMessage, InlineKeyboardMarkup, Message, ReplyKeyboardRemove

from bot.container import Services
from bot.dns_views import record_line
from bot.handlers.common import recipient_locale
from bot.keyboards import miniapp as kb
from bot.stored_message import StoredMessage
from i18n import t, use_locale
from services.dns import RecordPlan
from services.miniapp import (
    GITHUB,
    LEAVE,
    PAGES_HOST,
    WAIT,
    WAIT_SECONDS,
    DnsStep,
    MiniAppState,
    Wizard,
)
from services.notices import with_ok
from utils.display_time import when
from utils.formatting import code, h


# The FSM data: the keyboard with the editor's button is on the screen.
EDITOR_OPEN = "tpl_app"


async def put_away(message: Message, state: FSMContext, text: str) -> None:
    """*text*, and the keyboard with the editor's button goes."""
    await message.answer(text, reply_markup=ReplyKeyboardRemove())
    await state.update_data(**{EDITOR_OPEN: None})


async def put_away_open(message: Message | InaccessibleMessage | None, state: FSMContext | None) -> None:
    """The same, when the editor was left another way: the text came by hand, another screen was opened."""
    if state is None or message is None or isinstance(message, InaccessibleMessage):
        return
    if (await state.get_data()).get(EDITOR_OPEN):
        await put_away(message, state, t("mapp_closed"))


def why_text(fault: str, seen: str) -> str:
    """Why the page at the address in use cannot be opened."""
    return t(f"mapp_off_{fault}", seen=h(seen))


def waits_for(wizard: Wizard) -> str:
    """What the wait for the own domain lacks."""
    return t(f"mapp_wait_{wizard.found}", seen=h(wizard.seen)) if wizard.found else t("mapp_wait_first")


def menu_text(state: MiniAppState) -> str:
    """«🌐 Адрес мини-аппа»."""
    lines = [t("mapp_title"), "", t("mapp_intro"), "",
             t("mapp_address", address=code(state.address), kind=t("mapp_custom") if state.host else t("mapp_free")), ""]
    if state.moving:
        lines.append(t("mapp_moving"))
    elif not state.check.at:
        lines.append(t("mapp_never"))
    elif state.check.ok:
        lines.append(t("mapp_ok"))
    else:
        lines.append(t("mapp_bad", why=why_text(state.check.fault, state.check.seen)))
    if state.check.at and not state.moving:
        lines.append(t("mapp_checked", when=when(state.check.at)))
    return "\n".join(lines)


def github_text(name: str, related: str = "") -> str:
    said = t("mapp_github", name=h(name))
    return f"{said}\n\n{t('mapp_related', name=h(related))}" if related else said


def dns_text(step: DnsStep, name: str) -> str:
    """The second step: the record to write, or the one to be written by the owner."""
    if step.plan is not None and step.plan.after is not None:
        return f"{t('mapp_dns_create')}\n\n{record_line(step.plan.after)}"
    return t("mapp_dns_there") if step.there else t("mapp_dns_manual", name=h(name), target=PAGES_HOST)


def leave_text(name: str, plan: RecordPlan | None) -> str:
    if plan is None or plan.before is None:
        return t("mapp_leave_plain", name=h(name))
    return f"{t('mapp_leave_record', name=h(name))}\n\n{record_line(plan.before)}"


def wizard_screen(state: MiniAppState) -> tuple[str, InlineKeyboardMarkup]:
    """Where the wizard is now: its own message, edited in place while it waits."""
    wizard = state.wizard
    assert wizard is not None
    name = h(wizard.name)
    if wizard.step == GITHUB:
        return github_text(wizard.name), kb.github_keyboard()
    if wizard.step == LEAVE:
        if wizard.over:
            return t("mapp_leaving_over", why=why_text(wizard.found, wizard.seen)), kb.wait_keyboard(wizard)
        lines = [t("mapp_leaving", name=name)]
    elif wizard.step == WAIT:
        if wizard.over:
            return t("mapp_over", name=name, why=waits_for(wizard)), kb.wait_keyboard(wizard)
        lines = [t("mapp_waiting", name=name), "", t("mapp_wait_now", why=waits_for(wizard)), "",
                 t("mapp_wait_help", until=when(wizard.since + WAIT_SECONDS))]
    else:
        return t("mapp_moving"), kb.dns_keyboard(write=False)
    if wizard.at:
        lines += ["", t("mapp_checked", when=when(wizard.at))]
    return "\n".join(lines), kb.wait_keyboard(wizard)


class MiniAppNotifier:
    """What the background says in the owner's chat: the wait, in one message; its end, in a new one."""

    def __init__(self, bot: Bot, services: Services) -> None:
        self.bot: Any = bot
        self.services = services

    async def show(self, state: MiniAppState) -> None:
        wizard, service = state.wizard, self.services.miniapp
        if wizard is None or service is None:
            return
        chat = wizard.chat_id or wizard.actor
        screen = StoredMessage(bot=self.bot, chat_id=chat, message_id=wizard.message_id or None)

        async def moved() -> None:
            await service.shown_at(chat, int(screen.message_id or 0))

        screen.on_move = moved
        with use_locale(await recipient_locale(self.services, wizard.actor)):
            text, markup = wizard_screen(state)
        await screen.edit(None, text, reply_markup=markup)

    async def tell(self, ended: str, wizard: Wizard) -> None:
        """*ended*: done, back, over (services/miniapp.py ``_wait_round``)."""
        chat = wizard.chat_id or wizard.actor
        with use_locale(await recipient_locale(self.services, wizard.actor)):
            if ended == "over":
                text, markup = wizard_screen(MiniAppState(wizard=wizard))
            elif ended == "done":
                text, markup = t("mapp_done", name=h(wizard.name)), with_ok(kb.done_keyboard())
            else:
                text, markup = t("mapp_back"), with_ok(kb.back_keyboard())
            if ended != "over" and wizard.message_id:
                await StoredMessage(bot=self.bot, chat_id=chat, message_id=wizard.message_id).edit(
                    None, t("mapp_wait_ended", name=h(wizard.name)), reply_markup=with_ok())
        await self.bot.send_message(chat, text, reply_markup=markup)
