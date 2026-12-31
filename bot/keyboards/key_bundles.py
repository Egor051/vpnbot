"""Keyboards for the all-in-one subscription bundle screens.

Kept apart from ``bot/keyboards/keys.py`` because a bundle is a different entity
with its own callback namespace (``bundle:*``): sharing the key builders would
have meant threading an "is this a bundle?" flag through every one of them, and
the whole point of the flag gate is that these rows simply do not exist while
``SUBSCRIPTION_ENABLED`` is false.
"""

from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.formatters import bundle_status_text, bundle_title
from bot.person_routing import person_button
from i18n import t
from models.dto import KeyBundle
from models.enums import KeyBundleStatus
from services.key_templates import BundleTemplate
from services.routing_admin import PersonRouting
from services.template_text import template_title

# The bundle is usable (and revocable) only while it is active; a revoked one
# keeps stats/note/delete exactly like a revoked key does.
_LIVE_STATUSES = frozenset({KeyBundleStatus.ACTIVE})


def bundle_list_row(bundle: KeyBundle, page: int | None = None) -> list[InlineKeyboardButton]:
    """The bundle's row in the «My keys» keyboard: one button that opens its card. *page*: of the
    superadmin's list of the owner's keys, the card leads back to it.

    Singular, and only the title button. The list used to repeat every action
    (config · revoke · note · delete) under each entry — the same ones that
    :func:`bundle_actions_keyboard` already offers one tap away — which cost three
    keyboard rows per bundle and made a page of entries unreadable. Management
    happens on the item's own screen; the list only navigates to it.
    """
    return [
        InlineKeyboardButton(
            text=f"{bundle_title(bundle)} · {bundle_status_text(bundle.status)}",
            callback_data=f"bundle:open:{bundle.id}" if page is None else f"bundle:open:{bundle.id}:{bundle.user_id}:{page}",
        )
    ]


def bundle_of_user_keyboard(
    bundle: KeyBundle, page: int, access: Sequence[list[InlineKeyboardButton]] = ()
) -> InlineKeyboardMarkup:
    """A superadmin's card of somebody's subscription, opened from the list of their keys: the pause and the
    term. What the owner sets on it — the note, the fingerprint, the rules — is the owner's."""
    back = InlineKeyboardButton(text=t("btn_to_list"), callback_data=f"admin:ukeys:{bundle.user_id}:{page}")
    return InlineKeyboardMarkup(inline_keyboard=[*access, [back]])


def bundle_actions_keyboard(
    bundle: KeyBundle, *, has_vless: bool = False, personal: bool = False, routing: PersonRouting | None = None,
    access: Sequence[list[InlineKeyboardButton]] = (),
) -> InlineKeyboardMarkup:
    """The bundle actions, in the one order every manageable entity uses:
    config · note · fingerprint · revoke · delete — the same rows, in the same
    places, as :func:`bot.keyboards.keys.key_actions_keyboard`.

    ``has_vless`` says whether the bundle actually holds a VLESS child, since the
    fingerprint is a VLESS setting: a bundle provisioned while the Xray module was
    off has nothing to apply it to, and offering the row there would be a button
    whose only outcome is an error. It defaults to False so a caller that has not
    looked at the children never shows the row on a guess.

    There is no «Статистика» row — the traffic is on the bundle screen itself. *personal*:
    the superadmin's «личный шаблон» (bot/handlers/admin_template_text.py). *routing*: the
    switch of the rules the subscription carries (docs/routing.md); the button carries the
    value it sets. *access*: the admin's pause and term (bot/access_views.subscription_buttons).
    """
    rows: list[list[InlineKeyboardButton]] = []
    if bundle.status in _LIVE_STATUSES:
        rows.append([InlineKeyboardButton(text=t("btn_config"), callback_data=f"bundle:show:{bundle.id}")])
    rows.append([InlineKeyboardButton(text=t("btn_edit_note_key"), callback_data=f"bundle:note:{bundle.id}")])
    if bundle.status in _LIVE_STATUSES and has_vless:
        rows.append([InlineKeyboardButton(text=t("btn_change_fp"), callback_data=f"bundle:fp:{bundle.id}")])
    if bundle.status in _LIVE_STATUSES and routing is not None:
        rows.append([InlineKeyboardButton(text=person_button(routing), callback_data=f"bundle:rt:{bundle.id}:{int(not routing.on)}")])
    if bundle.status in _LIVE_STATUSES and personal:
        rows.append([InlineKeyboardButton(text=t("btn_tpl_personal"), callback_data=f"bundle:personal:{bundle.id}")])
    rows.extend(access)
    if bundle.status in _LIVE_STATUSES:
        rows.append([InlineKeyboardButton(text=t("btn_revoke"), callback_data=f"bundle:revoke:{bundle.id}")])
    rows.append([InlineKeyboardButton(text=t("btn_delete"), callback_data=f"bundle:delete:{bundle.id}")])
    rows.append([InlineKeyboardButton(text=t("btn_to_list"), callback_data="keys:list")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def bundle_awg_ack_keyboard() -> InlineKeyboardMarkup:
    """The single «Понятно» button under the AmneziaWG notice that opens the wizard.

    Deliberately one button and nothing else: the notice is not a decision, it is
    the one thing a user must have read before ordering a set that will not contain
    the protocol some of them came for. Acknowledging it *is* continuing.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_understood"), callback_data="keys:create:bundle:ack")]
        ]
    )


def bundle_template_keyboard(templates: Sequence[BundleTemplate]) -> InlineKeyboardMarkup:
    """The template choice of the all-in-one wizard: one row each in the order given, then cancel.

    Only the template's id travels in the callback — the handler checks the user may pick it.
    A template without one (bot/bundle_choice.seeded_templates: no template store) goes by its kind.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=template_title(template),
                    callback_data=f"keys:create:bundle:tpl:{template.id}" if template.id
                    else f"keys:create:bundle:kind:{template.kind}",
                )
            ]
            for template in templates
        ]
        + [[InlineKeyboardButton(text=t("btn_cancel"), callback_data="cancel")]]
    )


def bundle_confirm_keyboard(action: str, bundle_id: int) -> InlineKeyboardMarkup:
    """Confirm/cancel for a destructive bundle action, like the per-key one."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_confirm"), callback_data=f"bundle:confirm:{action}:{bundle_id}")],
            [InlineKeyboardButton(text=t("btn_cancel"), callback_data=f"bundle:open:{bundle_id}")],
        ]
    )
