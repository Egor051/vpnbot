
from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.formatters import key_status_text, key_type_label, xhttp_profile_label
from bot.keyboards.key_bundles import bundle_list_row
from i18n import t
from models.dto import KeyBundle, Relay, VpnKey
from models.enums import ISSUED_KEY_STATUSES, VpnKeyStatus, VpnKeyType
from services.key_titles import PROTOCOL_TITLES, type_fingerprint
from services.key_types import FINGERPRINTS, OwnType
from services.protocol_availability import Protocol

VALID_FINGERPRINTS = list(FINGERPRINTS)


def create_key_keyboard(
    *,
    xray_enabled: bool = True,
    awg_enabled: bool = True,
    xhttp_enabled: bool = False,
    hysteria2_enabled: bool = False,
    bundle_enabled: bool = False,
    own: Sequence[OwnType] = (),
    back_data: str = "keys:list",
) -> InlineKeyboardMarkup:
    """Build the protocol selection keyboard for creating a new key (step 1).

    With XHTTP disabled there is only one VLESS transport, so the VLESS button
    goes straight to TCP key creation (no redundant single-option transport
    step). The transport step is offered only when XHTTP is enabled.

    ``bundle_enabled`` adds the all-in-one subscription option. It defaults to
    False and the caller only passes True while ``SUBSCRIPTION_ENABLED`` is on, so
    with the flag off this keyboard is byte-identical to what it was before.

    ``back_data`` controls where the «back» button returns to so the flow can
    honour its entry point (the main menu vs. the «My keys» list).

    Order is VLESS · Hysteria2 · AmneziaWG · All-in-One: the two protocols that ride
    a subscription first, then the one that cannot, then the bundle of them all. *own*: the
    admin's own key types this user may issue, behind everything there always was.
    """
    rows: list[list[InlineKeyboardButton]] = []
    if xray_enabled:
        vless_data = "keys:proto:vless" if xhttp_enabled else "keys:create:xray"
        rows.append([InlineKeyboardButton(text="VLESS", callback_data=vless_data)])
    if hysteria2_enabled:
        rows.append([InlineKeyboardButton(text="Hysteria2", callback_data="keys:create:hy2")])
    if awg_enabled:
        rows.append([InlineKeyboardButton(text="AmneziaWG 2.0", callback_data="keys:create:awg")])
    if bundle_enabled:
        rows.append([InlineKeyboardButton(text=t("btn_all_in_one"), callback_data="keys:create:bundle")])
    rows.extend([InlineKeyboardButton(text=kt.name, callback_data=f"keys:create:own:{kt.code}")] for kt in own)
    rows.append([InlineKeyboardButton(text=t("btn_back"), callback_data=back_data)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def vless_transport_keyboard(*, xhttp_enabled: bool = False, tcp_enabled: bool = True) -> InlineKeyboardMarkup:
    """Build the VLESS transport selection keyboard (step 2, VLESS only). *tcp_enabled*
    False: VLESS TCP is not among the single keys this user may issue (key templates)."""
    rows: list[list[InlineKeyboardButton]] = []
    if tcp_enabled:
        rows.append([InlineKeyboardButton(text=PROTOCOL_TITLES[Protocol.XRAY], callback_data="keys:create:xray")])
    if xhttp_enabled:
        rows.append([InlineKeyboardButton(text=PROTOCOL_TITLES[Protocol.XHTTP], callback_data="keys:create:xhttp")])
    rows.append([InlineKeyboardButton(text=t("btn_back"), callback_data="keys:create")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def xhttp_profile_keyboard(profiles: tuple[str, ...] = ("base", "multi", "antisib")) -> InlineKeyboardMarkup:
    """Build the XHTTP transport-profile selection keyboard (step 3, VLESS XHTTP).

    Descriptions are shown in the prompt text; each button carries the key's
    name. Back returns to the VLESS transport step. *profiles*: the ones this
    user may issue (key templates; all by default).
    """
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text=xhttp_profile_label(profile), callback_data=f"keys:xhttp:profile:{profile}")]
        for profile in ("base", "multi", "antisib") if profile in profiles
    ]
    rows.append([InlineKeyboardButton(text=t("btn_back"), callback_data="keys:proto:vless")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def relay_route_keyboard(relays: list[Relay], *, direct: bool = True) -> InlineKeyboardMarkup:
    """The «Подключение» step: «Напрямую» (*direct*: the main server issues such keys) plus
    one «Через <label>» per relay that does.

    Shown only while at least one relay is offered. A relay button carries the
    relay's id (``keys:route:<id>``); the handler resolves it against the live
    snapshot, so a relay switched off or deleted meanwhile is refused there.
    """
    rows = [[InlineKeyboardButton(text=t("btn_route_direct"), callback_data="keys:route:direct")]] if direct else []
    rows.extend(
        [InlineKeyboardButton(text=t("btn_route_via", label=relay.label), callback_data=f"keys:route:{relay.id}")]
        for relay in relays
    )
    rows.append([InlineKeyboardButton(text=t("btn_cancel"), callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def keys_list_keyboard(
    items: list[VpnKey | KeyBundle],
    page: int = 0,
    has_next: bool = False,
    owner_user_id: int | None = None,
    total_pages: int = 1,
    back_data: str = "menu:main",
) -> InlineKeyboardMarkup:
    """Build the paginated «My keys» keyboard: one button per entry, then the nav.

    ``items`` is the page as the text above it renders it — keys and all-in-one
    subscriptions already interleaved in date order — so the buttons and the cards
    are guaranteed to line up. Each entry gets exactly one button, which opens that
    entry's own screen; every action (config, note, fingerprint, revoke, delete)
    lives there, in :func:`key_actions_keyboard` / :func:`bundle_actions_keyboard`.

    The list used to repeat those actions under every entry, which is where most of
    a page's keyboard rows went — three rows per key, so a full page was a dozen-odd
    rows of buttons duplicating a menu one tap away.
    """
    rows: list[list[InlineKeyboardButton]] = []
    for item in items:
        if isinstance(item, KeyBundle):
            rows.append(bundle_list_row(item, page if owner_user_id is not None else None))
            continue
        open_data = f"key:open:{item.id}"
        if owner_user_id is not None:
            open_data = f"key:open:{item.id}:{owner_user_id}:{page}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{key_type_label(item)} #{item.id} · {key_status_text(item)}",
                    callback_data=open_data,
                )
            ]
        )

    prev_page = page - 1
    next_page = page + 1
    page_prefix = f"admin:ukeys:{owner_user_id}" if owner_user_id is not None else "keys:list"
    if page > 0 or has_next:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(InlineKeyboardButton(text=t("btn_prev"), callback_data=f"{page_prefix}:{prev_page}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1} / {total_pages}", callback_data="noop"))
        if has_next:
            nav.append(InlineKeyboardButton(text=t("btn_next"), callback_data=f"{page_prefix}:{next_page}"))
        rows.append(nav)

    create_callback = f"admin:issue:{owner_user_id}" if owner_user_id is not None else "keys:create"
    rows.append([InlineKeyboardButton(text=t("btn_create_key"), callback_data=create_callback)])
    # In the admin view (a user's keys) «back» returns to that user's card, so it
    # must not read «to the main menu».
    back_key = "btn_back_to_user" if owner_user_id is not None else "btn_back_to_menu"
    rows.append([InlineKeyboardButton(text=t(back_key), callback_data=back_data)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def key_actions_keyboard(
    key: VpnKey, owner_user_id: int | None = None, page: int = 0, *, routing: bool = False,
    access: Sequence[list[InlineKeyboardButton]] = (),
) -> InlineKeyboardMarkup:
    """Build the actions keyboard for a single key based on its status.

    ONE order for every manageable entity — config · note · fingerprint · revoke ·
    delete — shared verbatim with :func:`bot.keyboards.key_bundles.bundle_actions_keyboard`,
    so muscle memory carries from a key to a subscription and back. Rows that do not
    apply (a revoked or a suspended key has no config, a non-Xray key has no fingerprint)
    drop out without the survivors moving relative to each other.

    There is no «Статистика» row: traffic is printed on the screen itself, so a
    button that only re-rendered the same numbers under a different heading was one
    tap between the user and something they were already looking at. *routing*: there are
    routing rules to go with it (docs/routing.md). *access*: the admin's pause and term
    (bot/access_views.key_buttons).
    """
    rows: list[list[InlineKeyboardButton]] = []
    if key.status == VpnKeyStatus.ACTIVE:
        rows.append([InlineKeyboardButton(text=t("btn_config"), callback_data=f"key:show:{key.id}")])
    if key.status != VpnKeyStatus.DELETED and owner_user_id is None:
        rows.append([InlineKeyboardButton(text=t("btn_edit_note_key"), callback_data=f"key:note:{key.id}")])
    if (key.status == VpnKeyStatus.ACTIVE and key.key_type == VpnKeyType.XRAY and owner_user_id is None
            and type_fingerprint(key) is None):  # set by its type: the card says so instead
        rows.append([InlineKeyboardButton(text=t("btn_change_fp"), callback_data=f"key:fp:{key.id}")])
    if key.status == VpnKeyStatus.ACTIVE and routing and owner_user_id is None:
        rows.append([InlineKeyboardButton(text=t("btn_rt_key"), callback_data=f"key:rules:{key.id}")])
    rows.extend(access)
    if key.status in ISSUED_KEY_STATUSES:
        revoke_data = f"key:revoke:{key.id}" if owner_user_id is None else f"key:revoke:{key.id}:{owner_user_id}:{page}"
        rows.append([InlineKeyboardButton(text=t("btn_revoke"), callback_data=revoke_data)])
    if key.status != VpnKeyStatus.DELETED:
        delete_data = f"key:delete:{key.id}" if owner_user_id is None else f"key:delete:{key.id}:{owner_user_id}:{page}"
        rows.append([InlineKeyboardButton(text=t("btn_delete"), callback_data=delete_data)])
    back_data = f"admin:ukeys:{owner_user_id}:{page}" if owner_user_id is not None else "keys:list"
    rows.append([InlineKeyboardButton(text=t("btn_to_list"), callback_data=back_data)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_keyboard(action: str, key_id: int, owner_user_id: int | None = None, page: int = 0) -> InlineKeyboardMarkup:
    """Build a confirm/cancel keyboard for an action on a key."""
    confirm_data = f"confirm:{action}:{key_id}"
    cancel_data = f"key:open:{key_id}"
    if owner_user_id is not None:
        confirm_data = f"{confirm_data}:{owner_user_id}:{page}"
        cancel_data = f"{cancel_data}:{owner_user_id}:{page}"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_confirm"), callback_data=confirm_data)],
            [InlineKeyboardButton(text=t("btn_cancel"), callback_data=cancel_data)],
        ]
    )


def fp_choice_keyboard() -> InlineKeyboardMarkup:
    """Build the fingerprint selection keyboard for Xray key creation."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_fp_firefox"),    callback_data="fp:firefox")],
            [InlineKeyboardButton(text="Chrome",               callback_data="fp:chrome")],
            [InlineKeyboardButton(text="Safari",               callback_data="fp:safari")],
            [InlineKeyboardButton(text="iOS",                  callback_data="fp:ios")],
            [InlineKeyboardButton(text="Android",              callback_data="fp:android")],
            [InlineKeyboardButton(text="Edge",                 callback_data="fp:edge")],
            [InlineKeyboardButton(text="360",                  callback_data="fp:360")],
            [InlineKeyboardButton(text="QQ",                   callback_data="fp:qq")],
            [InlineKeyboardButton(text=t("btn_fp_random"),     callback_data="fp:random")],
            [InlineKeyboardButton(text=t("btn_fp_randomized"), callback_data="fp:randomized")],
            [InlineKeyboardButton(text=t("btn_cancel"),        callback_data="cancel")],
        ]
    )


def mtu_choice_keyboard() -> InlineKeyboardMarkup:
    """Build the MTU value selection keyboard."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_mtu_recommended"), callback_data="mtu:1280")],
            [InlineKeyboardButton(text="1370", callback_data="mtu:1370")],
            [InlineKeyboardButton(text="1420", callback_data="mtu:1420")],
            [InlineKeyboardButton(text=t("btn_enter_manually"), callback_data="mtu:custom")],
            [InlineKeyboardButton(text=t("btn_cancel"), callback_data="cancel")],
        ]
    )


def after_key_created_keyboard(key: VpnKey) -> InlineKeyboardMarkup:
    """Build the keyboard shown after a key is created."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_open_key"), callback_data=f"key:open:{key.id}")],
            [InlineKeyboardButton(text=t("btn_my_keys"), callback_data="keys:list")],
            [InlineKeyboardButton(text=t("btn_back_to_menu"), callback_data="menu:main")],
        ]
    )


def expiry_choice_keyboard() -> InlineKeyboardMarkup:
    """Build the key expiry duration selection keyboard."""
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text=t("btn_permanent"), callback_data="expiry:permanent")],
        [InlineKeyboardButton(text=t("btn_7_days"), callback_data="expiry:7")],
        [InlineKeyboardButton(text=t("btn_30_days"), callback_data="expiry:30")],
        [InlineKeyboardButton(text=t("btn_enter_days"), callback_data="expiry:custom")],
        [InlineKeyboardButton(text=t("btn_cancel"), callback_data="cancel")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def trial_key_show_keyboard(key_id: int) -> InlineKeyboardMarkup:
    """Build the keyboard to reveal a trial key's config."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_get_config"), callback_data=f"trial:show:{key_id}")],
        ]
    )


def request_trial_keyboard() -> InlineKeyboardMarkup:
    """Build the keyboard to request a trial access."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_request_trial"), callback_data="trial:request")],
        ]
    )


def trial_protocol_keyboard(
    *, xray_enabled: bool = True, awg_enabled: bool = True, hysteria2_enabled: bool = False
) -> InlineKeyboardMarkup:
    """Build the protocol selection keyboard for a trial key."""
    rows: list[list[InlineKeyboardButton]] = []
    if xray_enabled:
        rows.append([InlineKeyboardButton(text="Xray(VLESS+XReality)", callback_data="trial:proto:xray")])
    if awg_enabled:
        rows.append([InlineKeyboardButton(text="AmneziaWG 2.0", callback_data="trial:proto:awg")])
    if hysteria2_enabled:
        rows.append([InlineKeyboardButton(text="Hysteria2", callback_data="trial:proto:hy2")])
    rows.append([InlineKeyboardButton(text=t("btn_cancel"), callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def after_key_deleted_keyboard() -> InlineKeyboardMarkup:
    """Build the keyboard shown after a key is deleted."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t("btn_my_keys"), callback_data="keys:list")],
            [InlineKeyboardButton(text=t("btn_back_to_menu"), callback_data="menu:main")],
        ]
    )
