"""«⏸ Пауза», «⏳ Срок» and «📊 Лимит трафика» of an admin (docs/access-limits.md#the-buttons): the buttons on the
card of a person, of a subscription and of a key, and the screens they open. The presses are in
bot/handlers/admin_access.py.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import resolve_locale, t
from models.access import is_blocked_user
from models.dto import KeyBundle, User, UserLimits, VpnKey
from models.enums import ISSUED_KEY_STATUSES, KeyBundleStatus, QuotaPeriod, UserRole
from services.access_state import on_pause
from services.access_view import PersonAccess
from services.key_expiry import days_noun_for
from services.user_texts import paragraphs
from utils.formatting import GB, code, format_gb, format_user_display, h, sentence

Rows = list[list[InlineKeyboardButton]]

PERSON, SUBSCRIPTION, KEY = "u", "b", "k"
PAUSE_DAYS = (1, 7, 30)
TERM_DAYS = (7, 30, 90)
QUOTA_GB = (50, 100, 200, 500)
# The order of the buttons, two in a row.
PERIODS = (QuotaPeriod.MONTH, QuotaPeriod.WEEK, QuotaPeriod.DAY, QuotaPeriod.DAYS30, QuotaPeriod.NEVER)
# «Until it is lifted», «without a term», «no limit».
NONE = "none"

_DATA = re.compile(r"acc:([a-z]+):([ubk]):([0-9]{1,19}):(-|[0-9]{1,6})((?::[0-9a-z]{1,16}){0,2})")


@dataclass(frozen=True, slots=True)
class Target:
    """What a button is about. *page*: of the list of a person's keys the card was opened from; None: a
    person, or a card opened from «Мои ключи»."""

    scope: str
    id: int
    page: int | None = None

    def data(self, action: str, *values: object) -> str:
        page = "-" if self.page is None else self.page
        return ":".join(map(str, ("acc", action, self.scope, self.id, page, *values)))


def parse_data(data: str | None) -> tuple[Target, list[str]] | None:
    """The target and the values of a button; None: it is none of ours."""
    found = _DATA.fullmatch(data or "")
    if found is None:
        return None
    _, scope, number, page, values = found.groups()
    return Target(scope, int(number), None if page == "-" else int(page)), values.split(":")[1:]


@dataclass(frozen=True, slots=True)
class Subject:
    """A target as its screens show it. *name*: HTML. *state*: why it is stopped, None: it is not.
    *paused*: by its own pause, the one the buttons change. *terms* and *stamp*: of its keys."""

    target: Target
    owner_id: int
    name: str
    state: str | None
    paused: bool
    term: str | None
    has_term: bool
    stamp: str
    # Whether the owner hears of a change: nobody is told what they do themselves.
    told: bool
    # The buttons with days that stay within the longest term the bot gives.
    days: tuple[int, ...] = ()
    limits: UserLimits | None = None
    quota: str | None = None


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _days(count: int) -> str:
    return f"{count} {days_noun_for(resolve_locale(), count)}"


def person_name(user: User) -> str:
    shown = format_user_display(user.telegram_user_id, user.username)
    return f"{shown} · {code(user.telegram_user_id)}" if user.username else shown


# ── on the cards ──────────────────────────────────────────────────────────────


def _pause_row(target: Target, paused: bool) -> list[InlineKeyboardButton]:
    if paused:
        return [_btn(t("btn_acc_resume"), target.data("r")), _btn(t("btn_acc_pause_change"), target.data("pause"))]
    return [_btn(t("btn_acc_pause"), target.data("pause"))]


def _has_access(user: User, access: PersonAccess) -> bool:
    """A person with access, and one who has a trial key and waits for it."""
    return not is_blocked_user(user) and (user.role is not UserRole.PENDING_USER or bool(access.terms))


def person_lines(user: User, access: PersonAccess | None, *, superadmin: bool) -> list[str]:
    """The state on the card of a person; the limit and the term for the superadmin, who sets them."""
    if access is None or not _has_access(user, access):
        return []
    lines = [h(access.state or t("acc_open"))]
    if superadmin and access.quota is not None:
        lines.append(t("quota_line", quota=h(access.quota)))
    if superadmin and access.term is not None:
        lines.append(t("acc_card_term", term=h(access.term)))
    return lines


def person_buttons(user: User, access: PersonAccess | None, *, superadmin: bool) -> Rows:
    """A moderator pauses everybody but staff; the limit and the term are the superadmin's."""
    if access is None or not _has_access(user, access):
        return []
    if not superadmin and user.role in (UserRole.SUPERADMIN, UserRole.MODERATOR):
        return []
    target = Target(PERSON, user.telegram_user_id)
    rows = [_pause_row(target, on_pause(access.limits, access.now))]
    if superadmin:
        term = [_btn(t("btn_acc_term"), target.data("term"))] if access.terms else []
        rows.append([_btn(t("btn_acc_quota"), target.data("lim")), *term])
    return rows


def subscription_buttons(bundle: KeyBundle, access: PersonAccess | None, page: int | None) -> Rows:
    if access is None or bundle.status is not KeyBundleStatus.ACTIVE:
        return []
    target = Target(SUBSCRIPTION, bundle.id, page)
    return _pause_and_term(target, on_pause(bundle, access.now), _btn(t("btn_acc_term"), target.data("term")))


def key_buttons(key: VpnKey, access: PersonAccess | None, page: int | None, *, subscriptions: bool) -> Rows:
    """The term of a key of a subscription is that of the subscription: the way to it stands there instead."""
    if access is None or key.status not in ISSUED_KEY_STATUSES:
        return []
    target = Target(KEY, key.id, page)
    bundle_id = access.bundle_of.get(key.id)
    other: InlineKeyboardButton | None = _btn(t("btn_acc_term"), target.data("term"))
    if bundle_id is not None:
        other = _btn(t("btn_acc_subscription"), Target(SUBSCRIPTION, bundle_id, page).data("card")) if subscriptions else None
    return _pause_and_term(target, on_pause(key, access.now), other)


def _pause_and_term(target: Target, paused: bool, other: InlineKeyboardButton | None) -> Rows:
    row = _pause_row(target, paused)
    if other is None:
        return [row]
    return [row, [other]] if paused else [[*row, other]]


# ── the screens ───────────────────────────────────────────────────────────────


def _head(title: str, subject: Subject, now: str | None) -> str:
    return "\n".join([t(title), subject.name, *([t("acc_now", state=h(now))] if now else [])])


def _told(subject: Subject) -> str:
    return t("acc_told") if subject.told else ""


def pause_text(subject: Subject) -> str:
    about = t(f"acc_pause_about_{subject.target.scope}")
    return paragraphs(_head("acc_pause_title", subject, subject.state), about, _told(subject))


def pause_keyboard(subject: Subject) -> InlineKeyboardMarkup:
    target = subject.target
    rows = [[_btn(t("btn_acc_resume"), target.data("r"))]] if subject.paused else []
    rows.append([_btn(t("btn_acc_until_resumed"), target.data("p", NONE))])
    rows.append([_btn(_days(count), target.data("p", count)) for count in PAUSE_DAYS])
    rows.append([_btn(t("btn_acc_date"), target.data("pd"))])
    return _with_back(rows, target)


def term_text(subject: Subject) -> str:
    about = f"acc_term_about_{subject.target.scope}" if subject.has_term else "acc_term_about_new"
    return paragraphs(_head("acc_term_title", subject, subject.term), t(about), _told(subject))


def term_keyboard(subject: Subject) -> InlineKeyboardMarkup:
    """The stamp in a button is of the terms it was drawn for: the second press of «+30» finds others and
    changes nothing."""
    target = subject.target
    plus = "+" if subject.has_term else ""
    rows = [[_btn(plus + _days(count), target.data("t", count, subject.stamp)) for count in subject.days]] if subject.days else []
    rows.append([_btn(t("btn_acc_date"), target.data("td"))])
    if subject.has_term:
        rows[-1].append(_btn(t("btn_acc_no_term"), target.data("t", NONE, subject.stamp)))
    return _with_back(rows, target)


def quota_text(subject: Subject) -> str:
    return paragraphs(_head("acc_quota_title", subject, subject.quota or t("acc_no_quota")), t("acc_quota_about"), t("acc_quota_how"))


def tenths(quota_bytes: int) -> int:
    """A quota as its button says it: in tenths of a GB."""
    return quota_bytes * 10 // GB


def quota_keyboard(subject: Subject, period: QuotaPeriod) -> InlineKeyboardMarkup:
    """The quota for *period*: another period is only another set of buttons, the amount changes the quota."""
    target, limits = subject.target, subject.limits
    now = limits.quota_bytes if limits is not None else None
    counted = limits.quota_period if limits is not None and now is not None else None
    choices = [_btn(("✅ " if choice is period else "") + sentence(t(f"acc_period_{choice.value}")), target.data("lim", choice.value))
               for choice in PERIODS]
    rows = _in_twos(choices)
    amounts = {count * GB for count in QUOTA_GB} | ({now} if now is not None else set())
    rows += _in_twos([
        _btn(("✅ " if amount == now and period is counted else "") + t("btn_acc_amount", amount=format_gb(amount)),
             target.data("q", period.value, tenths(amount)))
        for amount in sorted(amounts)])
    rows.append([_btn(t("btn_acc_own_amount"), target.data("qo", period.value))])
    if now is not None:
        rows.append([_btn(t("btn_acc_zero"), target.data("zero")), _btn(t("btn_acc_no_quota"), target.data("q", period.value, NONE))])
    return _with_back(rows, target)


def _in_twos(buttons: Sequence[InlineKeyboardButton]) -> Rows:
    return [list(buttons[start:start + 2]) for start in range(0, len(buttons), 2)]


def _with_back(rows: Rows, target: Target) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [_btn(t("btn_back"), target.data("card"))]])


def cancel_to(target: Target, action: str, *values: object) -> InlineKeyboardMarkup:
    """«Отмена» of a typed step: back to the screen it was opened from."""
    return InlineKeyboardMarkup(inline_keyboard=[[_btn(t("btn_cancel"), target.data(action, *values))]])


def days_of(raw: str, offered: Collection[int]) -> timedelta | None:
    """The days of a button; None: without an end. Raises ValueError for what no button has."""
    if raw == NONE:
        return None
    if raw not in map(str, offered):
        raise ValueError(raw)
    return timedelta(days=int(raw))


_AMOUNT = re.compile(r"([0-9]{1,7})(?:[.,]([0-9]))?\s*(?:гб|gb)?", re.IGNORECASE)


def bytes_of(amount: str) -> int | None:
    """A typed number of GB, one decimal at most; None: it is not one."""
    found = _AMOUNT.fullmatch(amount.strip())
    return of_tenths(int(found[1]) * 10 + int(found[2] or 0)) if found is not None else None


def of_tenths(count: int) -> int:
    """The bytes of *count* tenths of a GB, rounded up: :func:`tenths` and the screens say the same number."""
    return -(-count * GB // 10)
