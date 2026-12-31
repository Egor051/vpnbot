"""«📱 Устройства» of a person (docs/devices.md#the-screens): the button on the cards, the list of the devices and
the limit. The presses are in bot/handlers/devices.py.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.access_views import Rows, person_name
from bot.formatters import bundle_title
from i18n import t
from models.dto import User
from repositories.devices import Device, Places
from services.devices import CommonLimitFacts, PersonDevices, switched_off
from services.user_texts import paragraphs
from utils.display_time import when
from utils.formatting import h

ON_PAGE = 6
LIMITS = (1, 2, 3, 4, 5, 6, 8, 10, 15, 20)
COMMON = "common"
# A client can send as many names as it likes, and what is too long for a message loses its end: a screen shows so
# many apps and, of one device, so many subscriptions, and a button so much of a device's name.
SHOWN_APPS, SHOWN_TITLES, BUTTON_NAME = 6, 3, 40

# The card the screens were opened from.
PERSON, CABINET, SUBSCRIPTION = "a", "c", "s"

_DATA = re.compile(r"dev:[a-z]:([acs])([0-9]{1,18}):([0-9a-z]{0,12})")


@dataclass(frozen=True, slots=True)
class Origin:
    """The card the screens were opened from, where «Назад» leads: an admin's card of the person *id*, the
    viewer's own cabinet, or the card of their subscription *id*."""

    card: str
    id: int = 0

    def data(self, action: str, value: object = "") -> str:
        return f"dev:{action}:{self.card}{self.id}:{value}"

    @property
    def back(self) -> str:
        return {PERSON: f"admin:user:{self.id}", CABINET: "settings:cabinet", SUBSCRIPTION: f"bundle:open:{self.id}"}[self.card]


def parse_data(data: str | None) -> tuple[Origin, str] | None:
    """The origin and the value of a button; None: it is none of ours."""
    found = _DATA.fullmatch(data or "")
    return (Origin(found[1], int(found[2])), found[3]) if found is not None else None


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _limit(count: int) -> str:
    return str(count) if count else t("dev_no_limit")


def _whose(found: PersonDevices) -> str:
    return t("dev_limit_common" if found.own_limit is None else "dev_limit_own", limit=_limit(found.places.limit))


def device_name(device: Device) -> str:
    return ", ".join(filter(None, (device.model, device.os))) or t("dev_unnamed")


def _some(names: Sequence[str], shown: int) -> list[str]:
    """The first *shown* names, and how many more there are."""
    more = len(names) - shown
    return [*names[:shown], *([t("access_more", count=more)] if more > 0 else [])]


def _silent(app: str) -> str:
    """An app that names no device."""
    return t("dev_app_off", app=app) if switched_off(app) else app or t("dev_app_unnamed")


def _silent_line(found: PersonDevices) -> str:
    return t("dev_silent", apps=h(", ".join(_some([*map(_silent, found.silent)], SHOWN_APPS)))) if found.silent else ""


def devices_row(places: Places, origin: Origin) -> list[InlineKeyboardButton]:
    """The button on a card."""
    return [_btn(t("btn_devices", places=_places(places)), origin.data("l", 0))]


def _places(places: Places) -> str:
    return t("dev_of", used=places.used, limit=places.limit) if places.limit else str(places.used)


# ── the list ──────────────────────────────────────────────────────────────────


def list_screen(found: PersonDevices, origin: Origin, person: User, *, one_a_day: bool, page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    """*one_a_day*: the viewer is no superadmin: one device in 24 hours is theirs to unbind."""
    pages = max(1, -(-len(found.devices) // ON_PAGE))
    page = min(page, pages - 1)
    shown = list(enumerate(found.devices, start=1))[page * ON_PAGE:(page + 1) * ON_PAGE]
    of_admin, places = origin.card == PERSON, found.places
    head = [t("dev_title"), *([person_name(person)] if of_admin else []), t("dev_places", places=_places(places))]
    if places.keys:
        head.append(t("dev_keys", count=places.keys))
    if of_admin:
        head.append(_whose(found))
    wait = found.unbind_from if one_a_day else None
    unbinding = "" if not one_a_day else t("dev_one_a_day") if wait is None else t("dev_wait", time=h(when(wait)))
    text = paragraphs(
        "\n".join(head),
        "\n\n".join(_device_lines(n, device, found) for n, device in shown) or t("dev_none"),
        _silent_line(found),
        t("dev_about"),
        unbinding if found.devices else "",
    )
    rows = [] if wait is not None else [
        [_btn(t("btn_dev_unbind", n=n, device=device_name(device)[:BUTTON_NAME]), origin.data("a", device.short_id))]
        for n, device in shown]
    if pages > 1:
        turn = [_btn(t("btn_prev"), origin.data("l", page - 1))] if page else []
        rows.append([*turn, *([_btn(t("btn_next"), origin.data("l", page + 1))] if page + 1 < pages else [])])
    if of_admin:
        rows.append([_btn(t("btn_dev_limit"), origin.data("m"))])
    return text, _with_back(rows, origin.back)


def _device_lines(n: int, device: Device, found: PersonDevices) -> str:
    """The subscriptions stand there when the person has several of them."""
    on = [bundle_title(found.bundles[bundle_id]) for bundle_id in device.bundle_ids if bundle_id in found.bundles]
    line = [device.app or t("dev_app_unnamed"), when(device.last_seen), *(_some(on, SHOWN_TITLES) if len(found.bundles) > 1 else [])]
    return f"{n}. <b>{h(device_name(device))}</b>\n{h(' · '.join(line))}"


def ask_screen(device: Device, origin: Origin, *, one_a_day: bool) -> tuple[str, InlineKeyboardMarkup]:
    """*one_a_day*: as in :func:`list_screen`."""
    text = paragraphs(t("dev_ask", device=h(device_name(device))), t("dev_ask_about"), t("dev_one_a_day") if one_a_day else "")
    rows = [[_btn(t("btn_dev_unbind_yes"), origin.data("u", device.short_id))], [_btn(t("btn_cancel"), origin.data("l", 0))]]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


# ── the limit ─────────────────────────────────────────────────────────────────


def limit_screen(found: PersonDevices, origin: Origin, person: User, *, common: int) -> tuple[str, InlineKeyboardMarkup]:
    text = paragraphs(
        "\n".join([t("dev_limit_title"), person_name(person), _whose(found)]),
        t("dev_limit_about"),
        _silent_line(found),
        t("dev_limit_elsewhere"),
    )

    def choice(label: str, value: int | None) -> InlineKeyboardButton:
        return _btn(("✅ " if value == found.own_limit else "") + label, origin.data("s", COMMON if value is None else value))

    numbers = [choice(str(count), count) for count in LIMITS]
    rows = [[choice(t("btn_dev_common", limit=_limit(common)), None)], numbers[:5], numbers[5:], [choice(t("btn_dev_no_limit"), 0)]]
    return text, _with_back(rows, origin.data("l", 0))


def limit_said(limit: int | None, common: int) -> str:
    return t("dev_limit_set", limit=_limit(common) if limit is None else _limit(limit))


def common_limit_text(facts: CommonLimitFacts) -> str:
    """On the card of DEVICE_LIMIT_DEFAULT: who would be left without a subscription."""
    lines = [t("dev_facts", fetched=facts.fetched, bundles=facts.bundles)]
    if facts.silent:
        apps = ", ".join(_some([f"{_silent(app)} — {count}" for app, count in facts.apps], SHOWN_APPS))
        lines.append(t("dev_facts_silent", silent=facts.silent, apps=h(apps)))
    elif facts.bundles:
        lines.append(t("dev_facts_all_tell" if facts.fetched else "dev_facts_none"))
    return "\n".join(lines)


def _with_back(rows: Rows, back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[*rows, [_btn(t("btn_back"), back)]])
