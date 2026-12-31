
import re
from datetime import datetime, timedelta
from html import escape, unescape

from i18n import t
from utils.display_time import TIME, moment, zone, zone_label

GB = 1024**3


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


def format_traffic(value: int | None) -> str:
    """The traffic of an account, as the client apps print it: from 1 GB on always GB with one
    decimal, never TB, so the bot and the app show the same number. Below 1 GB (and for None)
    as :func:`format_bytes`."""
    if value is None or value < GB:
        return format_bytes(value)
    return f"{value / GB:.1f} GB"


def format_expiry_date(value: str | None) -> str:
    """The day a key's term ends, as the display zone has it (utils/display_time.py); the moment
    itself is the stored one."""
    if not value:
        return t("fmt_expiry_permanent")
    at = moment(value)
    if at is None:
        return str(value)
    day = at.astimezone(zone().tz)
    return t("fmt_expiry_date", day=day.day, month=t(f"fmt_month_{day.month}"), year=day.year)


def format_day(at: datetime, now: datetime, *, time: bool = True) -> str:
    """The day of *at* in the display zone, in a sentence: «1 января», with the year only when that is
    far away. *time*: and with the time, unless it is midnight."""
    local = at.astimezone(zone().tz)
    key = "fmt_day" if abs(at - now) < timedelta(days=300) else "fmt_expiry_date"
    day = t(key, day=local.day, month=t(f"fmt_month_{local.month}"), year=local.year)
    if not time or not (local.hour or local.minute):
        return day
    return t("fmt_day_time", day=day, time=local.strftime(TIME), zone=zone_label(at))


def sentence(text: str) -> str:
    """*text* with a capital letter: it stands alone."""
    return text[:1].upper() + text[1:]


def format_gb(value: int) -> str:
    """*value* bytes as a number of GB with one decimal at most. Rounded down: 100 of 100 is said only
    when nothing is left."""
    whole, tenth = divmod(value * 10 // GB, 10)
    return f"{whole}{t('fmt_decimal_mark')}{tenth}" if tenth else str(whole)


_HTML_TAG = re.compile(r"<[^<>]*>")


def html_to_plain_text(text: str) -> str:
    """The text of a Telegram-HTML message without its markup: tags dropped,
    entities decoded. For the plain-text resend of a message Telegram refused
    to parse."""
    return unescape(_HTML_TAG.sub("", text))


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
