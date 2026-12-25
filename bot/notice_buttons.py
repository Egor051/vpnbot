"""«✅ Понял»: the button under a message the bot sent by itself. It deletes that message for the
admin who pressed it (bot/handlers/admin.py notice_dismiss) and changes nothing else."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton

from i18n import t

DISMISS = "note:ok"
# The buttons of messages from before the common one, still in the chats, and the anomaly alert's.
DISMISS_CALLBACKS = (DISMISS, "admin:anomaly:dismiss", "admin:warp:alert:dismiss")


def dismiss_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(text=t("btn_notice_dismiss"), callback_data=DISMISS)
