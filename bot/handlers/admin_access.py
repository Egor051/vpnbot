"""«⏸ Пауза», «⏳ Срок» and «📊 Лимит трафика» of an admin: the presses and the typed dates and amounts
(docs/access-limits.md#the-buttons). The buttons and the texts are bot/access_views.py.

A moderator pauses and returns everybody but staff. The limit, the term, and the cards of a key and of a
subscription are the superadmin's. services/access_state.py checks the right once more and writes the audit;
the second factor is not asked for: whatever is done here is undone here (bot/totp_policy.py).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import partial

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot import access_views as views
from bot.access_views import KEY, NONE, PERSON, SUBSCRIPTION, Subject, Target
from bot.bundles import require_subscription_ui
from bot.container import Services
from bot.formatters import bundle_title, key_title
from bot.fsm.states import AccessStates
from bot.guards import require_superadmin
from bot.handlers.admin import user_card_view
from bot.handlers.common import InvalidCallbackData, answer_callback_error, answer_message_error, service_error_text
from bot.handlers.key_bundles import bundle_card_view
from bot.handlers.keys import key_card_view
from bot.messages import safe_callback_answer, safe_edit_message_text
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import working
from bot.rate_limit import RateLimiter
from i18n import t
from models.enums import QuotaPeriod
from services.access_state import AccessStateService, Paused, Settled, on_pause, terms_stamp
from services.access_view import person_access, term_text
from services.errors import InvalidOperation
from services.notices import with_ok
from services.user_texts import paragraphs
from utils.display_time import DATE, moment, parse_day, zone, zone_label
from utils.formatting import format_gb, h

router = Router()

Work = Callable[[AccessStateService], Awaitable[Settled]]

# The FSM data of a typed step: the button of its card, and the period of a typed amount.
TARGET, PERIOD = "acc_target", "acc_period"
# What is wrong with the line that was typed: another one may do. Any other refusal ends the step.
_TYPE_AGAIN = frozenset({"err_acc_date", "err_acc_amount", "err_pause_in_past", "err_expiry_out_of_reach", "err_quota_amount"})


# ── what every press goes through ─────────────────────────────────────────────


def _core(services: Services) -> AccessStateService:
    if services.access_state is None:
        raise InvalidOperation("the pauses, the terms and the limits are not wired", key="action_stale")
    return services.access_state


async def _enter(callback: CallbackQuery, state: FSMContext) -> bool:
    """A private chat with a message to edit. A typed step that is open ends: its screens lead here."""
    if not await ensure_private_callback(callback, t("admin_private_only_text")):
        return False
    await safe_callback_answer(callback)
    if await state.get_state() is not None:
        await state.clear()
    return callback.message is not None


def _parsed(data: str | None, *counts: int) -> tuple[Target, list[str]]:
    """The target of a button and its values, as many as one of *counts*."""
    parsed = views.parse_data(data)
    if parsed is None or len(parsed[1]) not in (counts or (0,)):
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return parsed


async def _require(services: Services, actor: int, target: Target, *, pause: bool = False) -> None:
    if target.scope == PERSON and pause:
        await services.users.require_may_pause(actor, target.id)
    else:
        await require_superadmin(services, actor)


async def _subject(services: Services, actor: int, target: Target) -> Subject:
    """*target* as its screens show it; refused when it is gone or takes neither a pause nor a term."""
    core = _core(services)
    held: Paused | None = None
    if target.scope == PERSON:
        owner_id = target.id
        name = views.person_name(await services.users.get_user(owner_id))
    elif target.scope == SUBSCRIPTION:
        require_subscription_ui(services)
        held = bundle = await services.key_bundle_views.get_for_actor(actor, target.id)
        owner_id, name = bundle.user_id, f"<b>{h(bundle_title(bundle))}</b>"
    else:
        held = key = await services.vpn_keys.get_for_actor(actor, target.id)
        owner_id, name = key.owner_user_id, f"<b>{h(key_title(key))}</b>"
    rows, limits, now = await core.of_person(owner_id)
    access = person_access(rows, limits, now)
    keys = [row for row in rows if row.kind != "socks5" and (
        target.scope == PERSON or target.id == (row.bundle_id if target.scope == SUBSCRIPTION else row.id))]
    if target.scope != PERSON:
        if not keys:
            raise InvalidOperation("nothing to pause or to extend", key="err_access_key_not_standing" if target.scope == KEY
                                   else "err_access_bundle_not_standing")
        if owner_id != actor:
            name += f" · {views.person_name(await services.users.get_user(owner_id))}"
    terms = [key.expires_at for key in keys]
    base = max([now, *(end for end in map(moment, terms) if end is not None)])
    longest = now + timedelta(days=services.settings.key_max_trial_days)
    states = {PERSON: access.state_of(access.stop), SUBSCRIPTION: access.bundle_state(target.id), KEY: access.key_state(target.id)}
    return Subject(
        target=target, owner_id=owner_id, name=name, state=states[target.scope],
        paused=on_pause(limits if target.scope == PERSON else held, now),
        term=term_text(access.terms if target.scope == PERSON else terms, now), has_term=any(terms), stamp=terms_stamp(keys),
        told=owner_id != actor,
        days=tuple(count for count in views.TERM_DAYS if base + timedelta(days=count) <= longest),
        limits=access.limits, quota=access.quota,
    )


async def _card(
    services: Services, rate_limiter: RateLimiter, actor: int, target: Target,
    screen: Message | InaccessibleMessage | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    """The card the buttons stand on: the very one its own button opens."""
    if target.scope == PERSON:
        return await user_card_view(services, actor, target.id)
    if target.scope == SUBSCRIPTION:
        require_subscription_ui(services)
        return await bundle_card_view(services, rate_limiter, actor, target.id, screen=screen, page=target.page)
    key = await services.vpn_keys.get_for_actor(actor, target.id)
    of_list = target.page is not None
    return await key_card_view(services, rate_limiter, actor, key, screen=screen,
                               owner_user_id=key.owner_user_id if of_list else None, page=target.page or 0)


def _done(said: str, settled: Settled) -> str:
    return f"✅ {said}" + (f"\n{t('acc_waiting')}" if settled.waiting else "")


async def _change(
    callback: CallbackQuery, services: Services, rate_limiter: RateLimiter, target: Target, title: str, said: str, work: Work
) -> None:
    """Do *work*, then the card again with *said* above it."""
    actor = callback.from_user.id
    async with working(callback.message, t(title), t("acc_step")):
        settled = await work(_core(services))
    text, markup = await _card(services, rate_limiter, actor, target, callback.message)
    await safe_edit_message_text(callback.message, paragraphs(_done(said, settled), text), reply_markup=markup)


# ── the card and the pause ────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("acc:card:"))
async def access_card(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """«Назад» of these screens, and the way from a key to its subscription."""
    try:
        if not await _enter(callback, state):
            return
        target, _ = _parsed(callback.data)
        await _require(services, callback.from_user.id, target, pause=True)
        text, markup = await _card(services, rate_limiter, callback.from_user.id, target, callback.message)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:pause:"))
async def access_pause_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«⏸ Приостановить»: until when."""
    try:
        if not await _enter(callback, state):
            return
        target, _ = _parsed(callback.data)
        await _require(services, callback.from_user.id, target, pause=True)
        subject = await _subject(services, callback.from_user.id, target)
        await safe_edit_message_text(callback.message, views.pause_text(subject), reply_markup=views.pause_keyboard(subject))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:p:"))
async def access_pause(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """The pause for some days, or until it is lifted."""
    try:
        if not await _enter(callback, state):
            return
        target, (raw,) = _parsed(callback.data, 1)
        actor = callback.from_user.id
        await _require(services, actor, target, pause=True)
        work = partial(_pause, actor=actor, target=target, until=_days(raw, views.PAUSE_DAYS))
        await _change(callback, services, rate_limiter, target, "acc_pause_title", t("acc_done_pause"), work)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:r:"))
async def access_resume(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """«▶️ Возобновить». What something else holds stays stopped, and the card says so."""
    try:
        if not await _enter(callback, state):
            return
        target, _ = _parsed(callback.data)
        actor = callback.from_user.id
        await _require(services, actor, target, pause=True)
        work = partial(_resume, actor=actor, target=target)
        await _change(callback, services, rate_limiter, target, "acc_pause_title", t("acc_done_resume"), work)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the term ──────────────────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("acc:term:"))
async def access_term_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«⏳ Срок»: how much more."""
    try:
        if not await _enter(callback, state):
            return
        target, _ = _parsed(callback.data)
        await _require(services, callback.from_user.id, target)
        subject = await _subject(services, callback.from_user.id, target)
        await safe_edit_message_text(callback.message, views.term_text(subject), reply_markup=views.term_keyboard(subject))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:t:"))
async def access_term(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """Some days more, or no term. The second press of a button finds other terms than it was drawn for: it
    adds nothing, and the card says so."""
    try:
        if not await _enter(callback, state):
            return
        target, (raw, seen) = _parsed(callback.data, 2)
        actor = callback.from_user.id
        await _require(services, actor, target)
        work = partial(_set_term, actor=actor, target=target, term=_days(raw, views.TERM_DAYS), seen=seen)
        try:
            await _change(callback, services, rate_limiter, target, "acc_term_title", t("acc_done_term"), work)
        except InvalidOperation as exc:
            if exc.key != "err_expiry_changed":
                raise
            text, markup = await _card(services, rate_limiter, actor, target, callback.message)
            await safe_edit_message_text(callback.message, paragraphs(service_error_text(exc), text), reply_markup=markup)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── the traffic limit ─────────────────────────────────────────────────────────


@router.callback_query(F.data.startswith("acc:lim:"))
async def access_quota_menu(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«📊 Лимит трафика», with the buttons of one period."""
    try:
        if not await _enter(callback, state):
            return
        target, values = _parsed(callback.data, 0, 1)
        await _require(services, callback.from_user.id, _person(target))
        subject = await _subject(services, callback.from_user.id, target)
        limits = subject.limits
        now = limits.quota_period if limits is not None and limits.quota_bytes is not None else QuotaPeriod.MONTH
        await safe_edit_message_text(callback.message, views.quota_text(subject), reply_markup=views.quota_keyboard(
            subject, _period(values[0]) if values else now))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:q:"))
async def access_quota(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """An amount, or «Без лимита»."""
    try:
        if not await _enter(callback, state):
            return
        target, (raw_period, raw) = _parsed(callback.data, 2)
        actor = callback.from_user.id
        await _require(services, actor, _person(target))
        period = _period(raw_period)
        if raw != NONE and not raw.isdecimal():
            raise InvalidCallbackData(t("invalid_callback_btn"))
        amount = views.of_tenths(int(raw)) if raw != NONE else None
        work = partial(_set_quota, actor=actor, target=target, amount=amount, period=period)
        await _change(callback, services, rate_limiter, target, "acc_quota_title", _quota_said(amount, period), work)
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:zero:"))
async def access_usage_reset(callback: CallbackQuery, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """«Обнулить расход»: what is used so far counts no more, the period goes on."""
    try:
        if not await _enter(callback, state):
            return
        target, _ = _parsed(callback.data)
        actor = callback.from_user.id
        await _require(services, actor, _person(target))
        work = partial(_reset_usage, actor=actor, target=target)
        await _change(callback, services, rate_limiter, target, "acc_quota_title", t("acc_done_zero"), work)
    except Exception as exc:
        await answer_callback_error(callback, exc)


# ── a typed date or amount ────────────────────────────────────────────────────


async def _ask(
    callback: CallbackQuery, state: FSMContext, services: Services, target: Target, step: State, prompt: str,
    back: InlineKeyboardMarkup, period: QuotaPeriod | None = None,
) -> None:
    subject = await _subject(services, callback.from_user.id, target)
    await state.set_state(step)
    await state.update_data({TARGET: target.data("card"), PERIOD: period.value if period is not None else None,
                             "cancel_target": f"admin:user:{subject.owner_id}"})
    await safe_edit_message_text(callback.message, f"{subject.name}\n\n{prompt}", reply_markup=back)


def _example() -> str:
    """A day that would do, as it is typed."""
    return (datetime.now(zone().tz) + timedelta(days=14)).strftime(DATE)


def _day(text: str) -> datetime:
    day = parse_day(text)
    if day is None:
        raise InvalidOperation("not a date", key="err_acc_date", params={"example": _example()})
    return day


@router.callback_query(F.data.startswith("acc:pd:"))
async def access_pause_date(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«📅 До даты» of a pause."""
    try:
        if not await _enter(callback, state):
            return
        target, _ = _parsed(callback.data)
        await _require(services, callback.from_user.id, target, pause=True)
        await _ask(callback, state, services, target, AccessStates.pause,
                   t("acc_pause_prompt", example=_example(), zone=zone_label()), views.cancel_to(target, "pause"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:td:"))
async def access_term_date(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«📅 До даты» of a term."""
    try:
        if not await _enter(callback, state):
            return
        target, _ = _parsed(callback.data)
        await _require(services, callback.from_user.id, target)
        await _ask(callback, state, services, target, AccessStates.term,
                   t("acc_term_prompt", example=_example(), zone=zone_label()), views.cancel_to(target, "term"))
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.callback_query(F.data.startswith("acc:qo:"))
async def access_quota_own(callback: CallbackQuery, state: FSMContext, services: Services) -> None:
    """«✏️ Свой лимит»: any amount, for the period the buttons were drawn for."""
    try:
        if not await _enter(callback, state):
            return
        target, (raw,) = _parsed(callback.data, 1)
        await _require(services, callback.from_user.id, _person(target))
        period = _period(raw)
        await _ask(callback, state, services, target, AccessStates.quota,
                   t("acc_quota_prompt", period=t(f"acc_period_{period.value}")), views.cancel_to(target, "lim", period.value), period)
    except Exception as exc:
        await answer_callback_error(callback, exc)


async def _typed(
    message: Message, state: FSMContext, services: Services, rate_limiter: RateLimiter, title: str,
    read: Callable[[str, int, Target], tuple[Work, str]], *, pause: bool = False,
) -> None:
    """What was typed, read by *read* into the work and what is said of it, for the actor and the target of
    the step."""
    if message.from_user is None or not await ensure_private_message(message, t("admin_private_only_text")):
        return
    actor = message.from_user.id
    try:
        target, _ = _parsed((await state.get_data()).get(TARGET))
        await _require(services, actor, target, pause=pause)
        try:
            work, said = read(message.text or "", actor, target)
            async with working(message, t(title), t("acc_step"), reply=True) as view:
                settled = await work(_core(services))
        except InvalidOperation as exc:
            if exc.key not in _TYPE_AGAIN:
                raise
            await message.answer(service_error_text(exc), reply_markup=with_ok())
            return
        await state.clear()
        text, markup = await _card(services, rate_limiter, actor, target)
        await view.result(paragraphs(_done(said, settled), text), markup)
    except Exception as exc:
        await state.clear()
        await answer_message_error(message, exc)


@router.message(AccessStates.pause)
async def access_pause_typed(message: Message, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """The day the access is back: from its first minute."""

    def read(text: str, actor: int, target: Target) -> tuple[Work, str]:
        return partial(_pause, actor=actor, target=target, until=_day(text)), t("acc_done_pause")

    await _typed(message, state, services, rate_limiter, "acc_pause_title", read, pause=True)


@router.message(AccessStates.term)
async def access_term_typed(message: Message, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """The last day of the access: to its last second."""

    def read(text: str, actor: int, target: Target) -> tuple[Work, str]:
        end = _day(text) + timedelta(hours=23, minutes=59, seconds=59)
        return partial(_set_term, actor=actor, target=target, term=end), t("acc_done_term")

    await _typed(message, state, services, rate_limiter, "acc_term_title", read)


@router.message(AccessStates.quota)
async def access_quota_typed(message: Message, state: FSMContext, services: Services, rate_limiter: RateLimiter) -> None:
    """An amount of GB, for the period the step was opened with."""
    raw_period = (await state.get_data()).get(PERIOD)

    def read(text: str, actor: int, target: Target) -> tuple[Work, str]:
        period, amount = _period(raw_period), views.bytes_of(text)
        if amount is None:
            raise InvalidOperation("not an amount", key="err_acc_amount")
        return partial(_set_quota, actor=actor, target=_person(target), amount=amount, period=period), _quota_said(amount, period)

    await _typed(message, state, services, rate_limiter, "acc_quota_title", read)


# ── small things ──────────────────────────────────────────────────────────────


def _person(target: Target) -> Target:
    """A limit is a person's: a key or a subscription in such a button is a bad one."""
    if target.scope != PERSON:
        raise InvalidCallbackData(t("invalid_callback_btn"))
    return target


def _period(raw: str | None) -> QuotaPeriod:
    try:
        return QuotaPeriod(raw or "")
    except ValueError:
        raise InvalidCallbackData(t("invalid_callback_btn")) from None


def _days(raw: str, offered: tuple[int, ...]) -> timedelta | None:
    try:
        return views.days_of(raw, offered)
    except ValueError:
        raise InvalidCallbackData(t("invalid_callback_btn")) from None


def _quota_said(amount: int | None, period: QuotaPeriod) -> str:
    if amount is None:
        return t("acc_done_no_quota")
    return t("acc_done_quota", amount=format_gb(amount), period=t(f"acc_period_{period.value}"))


# ── what the presses ask services/access_state.py for ─────────────────────────


async def _pause(core: AccessStateService, *, actor: int, target: Target, until: timedelta | datetime | None) -> Settled:
    if target.scope == PERSON:
        return await core.pause_user(actor, target.id, until)
    if target.scope == SUBSCRIPTION:
        return await core.pause_bundle(actor, target.id, until)
    return await core.pause_key(actor, target.id, until)


async def _resume(core: AccessStateService, *, actor: int, target: Target) -> Settled:
    if target.scope == PERSON:
        return await core.resume_user(actor, target.id)
    if target.scope == SUBSCRIPTION:
        return await core.resume_bundle(actor, target.id)
    return await core.resume_key(actor, target.id)


async def _set_term(
    core: AccessStateService, *, actor: int, target: Target, term: timedelta | datetime | None, seen: str | None = None
) -> Settled:
    if target.scope == PERSON:
        return await core.set_user_expiry(actor, target.id, term, seen=seen)
    if target.scope == SUBSCRIPTION:
        return await core.set_bundle_expiry(actor, target.id, term, seen=seen)
    return await core.set_key_expiry(actor, target.id, term, seen=seen)


async def _set_quota(core: AccessStateService, *, actor: int, target: Target, amount: int | None, period: QuotaPeriod) -> Settled:
    if amount is None:
        return await core.clear_quota(actor, target.id)
    return await core.set_quota(actor, target.id, amount, period)


async def _reset_usage(core: AccessStateService, *, actor: int, target: Target) -> Settled:
    return await core.reset_usage(actor, target.id)
