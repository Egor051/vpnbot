"""Keyboards of the admin «All-in-One» section (``admin:aio*`` callbacks).

The bulk operation over every active subscription (a plan screen, then a confirmation) and
the way to «🧩 Шаблоны», «🖥 Серверы» and «🧭 Маршрутизация».
"""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from i18n import t

# The synchronisation in callback data (the same in the buttons of older messages).
MODE_SYNC = "top"


def subscription_off_keyboard() -> InlineKeyboardMarkup:
    """The section while the subscription is off: switching it on (a plan first), back."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_sub_on"), callback_data="admin:aio:on")],
            [InlineKeyboardButton(text=t("btn_back"), callback_data="admin:grp:infra")],
        ]
    )


def subscription_off_confirm_keyboard() -> InlineKeyboardMarkup:
    """Under what stops working."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_sub_off_yes"), callback_data="admin:aio:off:yes")],
            [InlineKeyboardButton(text=t("btn_cancel"), callback_data="admin:aio")],
        ]
    )


def admin_bundles_panel_keyboard(*, published: bool = True) -> InlineKeyboardMarkup:
    """The section screen: the bulk operation, «🧩 Шаблоны», «🖥 Серверы», «🧭 Маршрутизация», «💬 Поддержка и
    объявление», the endpoint's switch, back. *published*: the endpoint has a public port, else it gets one."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_aio_sync"), callback_data=f"admin:aio:plan:{MODE_SYNC}")],
            [InlineKeyboardButton(text=t("btn_tpl_section"), callback_data="tpl:menu")],
            [InlineKeyboardButton(text=t("btn_srv_section"), callback_data="srv:menu")],
            [InlineKeyboardButton(text=t("btn_rt_section"), callback_data="rt:menu")],
            [InlineKeyboardButton(text=t("btn_say_section"), callback_data="admin:aio:say")],
            *([] if published else [[InlineKeyboardButton(text=t("btn_sub_on"), callback_data="admin:aio:on")]]),
            [InlineKeyboardButton(text=t("btn_sub_off"), callback_data="admin:aio:off")],
            [InlineKeyboardButton(text=t("btn_back"), callback_data="admin:grp:infra")],
        ]
    )


def admin_bundles_confirm_keyboard() -> InlineKeyboardMarkup:
    """Run / cancel under a plan that has something to change."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_aio_run"), callback_data=f"admin:aio:run:{MODE_SYNC}")],
            [InlineKeyboardButton(text=t("btn_cancel"), callback_data="admin:aio")],
        ]
    )


def admin_bundles_back_keyboard() -> InlineKeyboardMarkup:
    """Back to the section, or to the admin panel — under a plan or a final report."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_aio_back"), callback_data="admin:aio")],
            [InlineKeyboardButton(text=t("btn_admin_panel"), callback_data="admin:panel")],
        ]
    )
