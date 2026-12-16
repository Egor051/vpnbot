
from datetime import datetime, timezone
import re
from html import escape, unescape
from zoneinfo import ZoneInfo

from i18n import t


MSK_TZ = ZoneInfo("Europe/Moscow")


def h(value: object) -> str:
    return escape(str(value), quote=False)


def code(value: object) -> str:
    return f"<code>{h(value)}</code>"


def pre(value: object) -> str:
    return f"<pre>{h(value)}</pre>"


def format_bytes(value: int | None) -> str:
    if value is None:
        return t("no_data")
    try:
        size = max(int(value), 0)
    except (TypeError, ValueError, OverflowError):
        return t("no_data")
    units = ("B", "KB", "MB", "GB", "TB")
    amount = float(size)
    unit = units[0]
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            break
        amount /= 1024
    if unit == "B":
        return f"{size} B"
    return f"{amount:.2f} {unit}"


# Every text below goes through i18n (the active locale), never a literal: these
# helpers render values on English screens too. A timestamp without an offset is
# read as UTC, like every timestamp the database stores (adapters/clock.py) and
# like repositories.traffic_stats.hour_utc_from_iso; it is shown in Moscow time.
def _from_iso_utc(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def format_expiry_date(value: str | None) -> str:
    if not value:
        return t("fmt_expiry_permanent")
    try:
        dt_msk = _from_iso_utc(value).astimezone(MSK_TZ)
    except ValueError:
        return str(value)
    return t("fmt_expiry_date", day=dt_msk.day, month=t(f"fmt_month_{dt_msk.month}"), year=dt_msk.year)


_HTML_TAG = re.compile(r"<[^<>]*>")


def html_to_plain_text(text: str) -> str:
    """The text of a Telegram-HTML message without its markup: tags dropped,
    entities decoded. For the plain-text resend of a message Telegram refused
    to parse."""
    return unescape(_HTML_TAG.sub("", text))


def format_msk_time(value: datetime) -> str:
    """A wall-clock time (HH:MM:SS) in the display zone, with its zone label.

    For the «обновлено …» marks of the dashboard and the server status (audit
    Z04-044): they printed a bare UTC time while every other screen shows Moscow
    time. A naive datetime is read as UTC, like _from_iso_utc.
    """
    aware = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return t("fmt_msk_datetime", value=aware.astimezone(MSK_TZ).strftime("%H:%M:%S"))


def format_msk_datetime(value: str | None) -> str:
    if not value:
        return t("no_data")
    try:
        dt_msk = _from_iso_utc(value).astimezone(MSK_TZ)
    except ValueError:
        return str(value)
    return t("fmt_msk_datetime", value=dt_msk.strftime("%d.%m.%Y %H:%M:%S"))


def format_user_display(telegram_user_id: int | None, username: str | None) -> str:
    if username:
        clean = username.lstrip("@")
        if clean:
            return f"@{h(clean)}"
    if telegram_user_id is None:
        return t("fmt_unknown_user")
    return f"tg{telegram_user_id}"


def format_greeting_name(telegram_user_id: int, first_name: str | None, username: str | None) -> str:
    if first_name:
        return h(str(first_name))
    if username:
        return h(username.lstrip("@"))
    return str(telegram_user_id)
