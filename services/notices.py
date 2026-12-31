"""«✅ Ок» under every message the bot sends by itself and every answer that ends a dialog.

:func:`with_ok` puts it in the last row, under whatever buttons the message has. A press deletes
that one message and does nothing else (bot/middlewares/notice_ok.py). The button is in the active
language: for another user call :func:`with_ok` inside ``i18n.use_locale``.

Not for a card that waits for a decision (it would take «Подтвердить» away), a progress message the
bot goes on editing, a key or a file, or a text to be copied: tests/test_notice_ok.py holds the list
and fails on a new message without the button.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from i18n import t

if TYPE_CHECKING:
    # At run time only where a keyboard is built: the subscription's process imports this module
    # through services.ufw and warp.manager, and aiogram is nine tenths of its start
    # (tests/test_subscription_imports.py).
    from aiogram.types import InlineKeyboardMarkup

OK_CALLBACK = "notice:ok"
# The buttons of messages sent before the common one; they are still in the chats.
OK_CALLBACKS = frozenset({OK_CALLBACK, "note:ok", "admin:anomaly:dismiss", "admin:warp:alert:dismiss"})


def with_ok(markup: InlineKeyboardMarkup | None = None) -> InlineKeyboardMarkup:
    """The rows of *markup* (left as it is) and «✅ Ок» as the last one — once."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    rows = [list(row) for row in markup.inline_keyboard] if markup is not None else []
    if not any(button.callback_data == OK_CALLBACK for row in rows for button in row):
        rows.append([InlineKeyboardButton(text=t("btn_notice_ok"), callback_data=OK_CALLBACK)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def leads_on(markup: object) -> bool:
    """Whether *markup* has an inline button besides «✅ Ок»: one that opens or does something."""
    from aiogram.types import InlineKeyboardMarkup

    return isinstance(markup, InlineKeyboardMarkup) and any(
        button.callback_data != OK_CALLBACK for row in markup.inline_keyboard for button in row)
