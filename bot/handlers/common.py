
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message, User as TgUser

from bot.access_views import Rows
from bot.availability import Availability, current_availability
from bot.container import Services
from bot.device_views import Origin, devices_row
from bot.formatters import main_menu_text
from bot.keyboards.common import back_to_menu, faq_answer_keyboard, faq_keyboard, faq_page_count, main_menu
from bot.messages import (
    awg_config_filename,
    callback_answered,
    is_stale_callback_query_error,
    safe_callback_answer,
    safe_edit_message_text,
)
from bot.private_chat import ensure_private_callback, ensure_private_message
from bot.progress import reading
from bot.protocol_texts import faq_answer, faq_topics
from bot.rate_limit import RateLimiter, RateLimitExceeded
from config.settings import SettingsError
from i18n import t
from models.dto import KeyTrafficStatsView, OwnerTrafficTotals, Relay, TelegramUserProfile, VpnKey
from models.enums import UserRole, VpnKeyType
from services.access_state import AccessStateService
from services.access_view import PersonAccess, person_access
from services.devices import DeviceService
from services.errors import AccessDenied, InvalidOperation, NotFound, ServiceError
from services.key_bundles import member_of, member_protocol
from services.key_titles import own_types
from services.key_types import OwnType, OwnTypeGone, offered_types
from services.notices import with_ok
from services.relay import ServerRefuses, single_routes
from services.service_text import said_params, say
from utils.formatting import h

router = Router()
logger = logging.getLogger(__name__)


def profile_from_tg(user: TgUser) -> TelegramUserProfile:
    """Build a TelegramUserProfile from an aiogram user object."""
    return TelegramUserProfile(
        telegram_user_id=user.id,
        username=user.username,
        first_name=user.first_name,
    )


async def config_delivery(
    services: Services,
    actor_user_id: int,
    key: VpnKey,
    *,
    audit: bool = True,
    now_unix: int | None = None,
) -> tuple[str, BufferedInputFile | None]:
    """Resolve what a key's config delivery consists of, per protocol.

    Returns ``(payload, document)`` where ``payload`` is verbatim what a client
    needs — a ``vless://``/``hysteria2://`` URI, or the AmneziaWG ``.conf`` body —
    and ``document`` is the ``.conf`` upload for AWG (``None`` for the URI-based
    protocols, whose config fits in the card and its QR).

    One resolver for every delivery path (the «Конфиг» button, the create wizard,
    the trial reveal) so a protocol cannot end up with a QR on one screen and no QR
    on another. AWG's config is read once and reused for both the file and the QR,
    which also keeps it to a single trip through the service lock.

    For VLESS the link goes through :meth:`services.xray.XrayService.delivery_link`,
    which resolves bundle membership, so a bundle child's QR carries the same
    rotating spiderX the subscription serves. *now_unix* is the instant the screen's
    text was rendered at; passing it keeps the QR and the text one string.
    """
    if key.key_type == VpnKeyType.XRAY:
        return await services.xray.delivery_link(key, now_unix=now_unix), None
    if key.key_type == VpnKeyType.HYSTERIA2:
        return services.hysteria.connection_link(key), None
    plain = await services.awg.get_awg_client_config_plain(actor_user_id, key.id, audit=audit)
    return plain, BufferedInputFile(plain.encode("utf-8"), filename=awg_config_filename(key))


# Protocols a key can be issued «через relay» for: the relay forwards TCP+UDP/443,
# which is where VLESS (every transport) and Hysteria2 live. AmneziaWG does not.
RELAY_PROTOCOLS: frozenset[str] = frozenset({VpnKeyType.XRAY.value, VpnKeyType.HYSTERIA2.value})


def single_member(key_type: str, transport: str, xhttp_profile: str | None) -> str:
    """The name a server's policy knows a single key by (services/relay.server_protocol)."""
    if key_type == VpnKeyType.XRAY.value:
        return "xray_tcp" if transport == "tcp" else f"xray_http_{xhttp_profile or 'base'}"
    return key_type


async def issues_as_staff(services: Services, user_id: int) -> bool:
    """Whether a server that gives single keys to the admins only gives them to this user."""
    return (await services.users.get_user(user_id)).role in (UserRole.SUPERADMIN, UserRole.MODERATOR)


def single_key_routes(services: Services, member: str, *, admin: bool) -> tuple[bool, list[Relay]]:
    """What the «Подключение» step offers for a single key of *member*: whether the direct
    way, and the relays, in relay order. Refused when no server issues such a key now.

    One source for the user and the admin wizard — the snapshot the link renderer reads and
    the services check again — so a wizard never offers what could not then be issued.
    """
    snapshot = services.relays.snapshot
    routes = single_routes(snapshot, member, admin=admin)
    if not routes:
        raise ServerRefuses(f"no server issues {member}", key="err_srv_no_routes")
    return None in routes, [relay for relay in snapshot.relays if relay.name in routes]


async def own_types_offered(services: Services, user_id: int, available: Availability) -> list[OwnType]:
    """The admin's own key types (docs/key-types.md) this user may issue a single key of NOW: the type
    is for them, the protocol of its base is on, and a server gives them such a key."""
    if not own_types().items:
        return []
    admin = await issues_as_staff(services, user_id)
    return [own for own in offered_types(own_types(), admin=admin)
            if member_protocol(member_of(own.base)) in available
            and single_routes(services.relays.snapshot, own.base, admin=admin)]


async def require_own_type_offered(services: Services, user_id: int, code: str) -> OwnType:
    """The type of a button; refused when this user may not issue it now — a stale button too."""
    offered = await own_types_offered(services, user_id, await current_availability(services))
    own = next((own for own in offered if own.code == code), None)
    if own is None:
        raise OwnTypeGone(code)
    return own


def wizard_parts(own: OwnType) -> dict[str, str]:
    """What the «Создать ключ» wizards keep about a key of *own*: the parts of its base."""
    member = member_of(own.base)
    return {"key_type": member.key_type.value, "transport": member.transport, "xhttp_profile": member.xhttp_profile}


def chosen_relay(services: Services, raw_relay_id: str) -> Relay | None:
    """The enabled relay a «Через <label>» button addresses, or None if it is gone.

    Resolved against the live snapshot, so a callback replayed after the relay
    was switched off or deleted is refused up front instead of walking the rest
    of the wizard only to fail at the service layer.
    """
    relay_id = parse_int_callback(raw_relay_id)
    if relay_id is None:
        return None
    relay = services.relays.snapshot.by_id(relay_id)
    if relay is None or not relay.enabled or not relay.host:
        return None
    return relay


async def is_admin(services: Services, user_id: int) -> bool:
    """Return whether the given user is a superadmin."""
    try:
        user = await services.users.get_user(user_id)
    except NotFound:
        return False
    return user.role == UserRole.SUPERADMIN


async def main_menu_markup(services: Services, user_id: int) -> InlineKeyboardMarkup:
    """The main menu for this user: with the admin panel entry for a superadmin,
    the moderator panel entry for a moderator, neither for everybody else."""
    try:
        role = (await services.users.get_user(user_id)).role
    except NotFound:
        role = None
    return main_menu(role == UserRole.SUPERADMIN, is_moderator=role == UserRole.MODERATOR)


class InvalidCallbackData(ValueError):
    """Raised when a callback payload cannot be parsed; shown to the user verbatim."""


# Cooldown between two live backend samples for the same viewer. Traffic is now
# printed on the key/subscription screen itself instead of behind a button, so this
# runs on plain navigation: within the cooldown the screen falls back to the cached
# counters (at most one background-loop interval old) rather than refusing to open.
STATS_REFRESH_COOLDOWN_SECONDS = 5


def admin_owner_context(key: VpnKey, actor_user_id: int) -> int | None:
    """The ``owner_user_id`` a key screen must be rendered under, or None.

    Not None means "an admin is looking at somebody else's key", and every key
    screen has to know it: the keyboard then drops the owner-only actions (note,
    fingerprint) and its «to list» button goes back to that user's key list
    rather than the admin's own.

    It lives here, next to :func:`stats_views_for_screen`, because it is the same
    question asked by two modules. ``bot/handlers/callbacks.py`` used to skip it
    when re-rendering a key card after a cancel, so an admin who cancelled out of
    a wizard got the owner's keyboard on a foreign key — the same screen, reached
    two ways, offering two different sets of buttons.
    """
    return key.owner_user_id if key.owner_user_id != actor_user_id else None


async def stats_views_for_screen(
    services: Services,
    rate_limiter: RateLimiter,
    actor_user_id: int,
    keys: list[VpnKey],
    *,
    message: Message | InaccessibleMessage | None = None,
) -> list[KeyTrafficStatsView] | None:
    """Traffic for the keys of one screen — live when allowed, cached otherwise. *message*: the
    screen's, which says so while a slow backend is asked.

    Returns ``None`` only when nothing at all could be read, which the callers
    render as "no figures yet" instead of as zeroes. A screen must never fail to
    open because a backend is down: this swallows the sampling error (already
    logged by the stats service) and degrades to whatever the database holds.
    """
    if not keys:
        return []
    try:
        rate_limiter.check(actor_user_id, "stats_refresh", STATS_REFRESH_COOLDOWN_SECONDS)
    except RateLimitExceeded:
        return await _cached_stats_views(services, keys)
    try:
        if message is None:
            return await services.traffic_stats.refresh_views(keys)
        async with reading(message, t("read_title_traffic")):
            return await services.traffic_stats.refresh_views(keys)
    except Exception:
        logger.warning("Live traffic sample failed; falling back to cached figures", exc_info=True)
        return await _cached_stats_views(services, keys)


async def owner_traffic_for_screen(
    services: Services, actor_user_id: int, owner_user_id: int
) -> OwnerTrafficTotals | None:
    """The all-time traffic of the account a screen is about — the owner's, not the viewer's.

    None when the actor may not see it: the screen is shown without the line. Read it AFTER
    :func:`stats_views_for_screen`, which writes fresh counters to the database.
    """
    try:
        return await services.vpn_keys.traffic_summary_for_actor(actor_user_id, owner_user_id)
    except AccessDenied:
        return None


async def is_superadmin(services: Services, user_id: int) -> bool:
    """Whether the viewer's card has the superadmin's buttons. Best effort: the services check the right
    themselves."""
    try:
        return (await services.users.get_user(user_id)).role is UserRole.SUPERADMIN
    except Exception:
        logger.debug("the viewer's role is not known", exc_info=True)
        return False


async def access_for_screen(services: Services, owner_user_id: int) -> PersonAccess | None:
    """What is stopped of what the owner of a screen has, why, and their traffic quota (docs/access-limits.md).
    The caller has checked who asks. Best effort: no screen is refused for it."""
    service: AccessStateService | None = getattr(services, "access_state", None)
    if service is None:
        return None
    try:
        return person_access(*await service.of_person(owner_user_id))
    except Exception:
        logger.warning("what is stopped for the user %s is not known", owner_user_id, exc_info=True)
        return None


async def devices_button(services: Services, owner_user_id: int, origin: Origin, *, superadmin: bool) -> Rows:
    """«📱 Устройства» on a card of the person (docs/devices.md): people have it once there is a limit for
    them, a superadmin always. Best effort, as :func:`access_for_screen`."""
    service: DeviceService | None = getattr(services, "devices", None)
    if service is None:
        return []
    try:
        if not superadmin and not await service.limit(owner_user_id):
            return []
        return [devices_row((await service.of_person(owner_user_id)).places, origin)]
    except Exception:
        logger.warning("the devices of the user %s are not known", owner_user_id, exc_info=True)
        return []


async def _cached_stats_views(services: Services, keys: list[VpnKey]) -> list[KeyTrafficStatsView] | None:
    try:
        cached = await services.traffic_stats.cached_for_keys(keys)
    except Exception:
        logger.warning("Cached traffic read failed", exc_info=True)
        return None
    return [KeyTrafficStatsView(key=key, owner=None, stats=cached.get(key.id)) for key in keys]


def parse_int_callback(value: str) -> int | None:
    """Parse an integer from a callback suffix; returns None instead of raising."""
    try:
        return int(value)
    except (ValueError, OverflowError):
        return None


_SAFE_EXCEPTIONS = (
    AccessDenied,
    InvalidOperation,
    NotFound,
    ServiceError,
    SettingsError,
    InvalidCallbackData,
    RateLimitExceeded,
)


async def recipient_locale(services: Services, user_id: int) -> str | None:
    """The stored language of a user the bot writes to on someone else's update.

    The active locale is the actor's (LocaleMiddleware), so a notice to another
    user — an access decision, a block, a delivered key, a new request for the
    admins — must be rendered under ``i18n.use_locale(recipient_locale(...))``.
    None (no stored choice, unknown user, lookup failure) means the bot default.
    """
    try:
        user = await services.users.get_user(user_id)
    except Exception:
        return None
    language = getattr(user, "language", None)
    return language if isinstance(language, str) else None


def service_error_text(exc: Exception) -> str:
    """Return a user-safe message for the exception, hiding internal errors.

    When a service error carries an i18n ``key`` it is rendered in the actor's
    active locale; otherwise the exception's own (Russian) message is shown, so
    un-migrated raises degrade to the pre-i18n behaviour rather than leaking a
    raw identifier or an internal error. What a helper said — the text of a
    keyless error, an ``error`` parameter — is said in the reader's language too
    (services/service_text.py)."""
    if isinstance(exc, _SAFE_EXCEPTIONS):
        key = getattr(exc, "key", None)
        if key:
            return t(key, **said_params(getattr(exc, "params", None) or {}))
        return say(str(exc))
    return t("internal_error")


async def answer_callback_error(callback: CallbackQuery, exc: Exception) -> None:
    """Show an error of a failed callback, logging unexpected errors.

    An alert — unless the callback has had its answer (or is too old for one): Telegram shows
    only the first, so a refusal that came after «выполняю…» was seen by nobody. Then the
    reason is a message."""
    if is_stale_callback_query_error(exc):
        logger.debug("Ignoring stale callback query error while handling callback: %s", exc)
        return
    if not isinstance(exc, _SAFE_EXCEPTIONS):
        logger.exception("Unhandled callback error")
    text = service_error_text(exc)
    if not callback_answered(callback) and await safe_callback_answer(callback, text, show_alert=True) is not False:
        return
    message = getattr(callback, "message", None)
    if message is None or isinstance(message, InaccessibleMessage) or not hasattr(message, "answer"):
        return
    try:
        await message.answer(h(text), reply_markup=with_ok())
    except TelegramAPIError as error:
        logger.warning("The reason of a failed callback was not delivered: %s", error)


async def show_callback_error(callback: CallbackQuery, exc: Exception, markup: InlineKeyboardMarkup | None) -> None:
    """The screen already says «запускается…» and the start was refused: the reason takes its
    place (with *markup*, the way back) — it never stays hanging."""
    if not isinstance(exc, _SAFE_EXCEPTIONS):
        logger.exception("Unhandled callback error")
    await safe_edit_message_text(callback.message, "❌ " + h(service_error_text(exc)), reply_markup=markup)


async def answer_message_error(message: Message, exc: Exception) -> None:
    """Reply with an error message for a failed message handler, logging unexpected errors."""
    if not isinstance(exc, _SAFE_EXCEPTIONS):
        logger.exception("Unhandled message error")
    await message.answer(service_error_text(exc), reply_markup=back_to_menu())


async def faq_page_view(services: Services, page: int = 1) -> tuple[str, InlineKeyboardMarkup]:
    """One page of the FAQ list: its title and its topic buttons.

    The topic list is read from availability at this instant, so a topic about a
    switched-off protocol (MTU without AWG, fingerprint without Xray, proxies
    without either proxy) is neither listed nor counted in the page total.
    """
    topics = faq_topics(await current_availability(services))
    total = faq_page_count(topics)
    page = max(1, min(page, total))
    return t("faq_page_title").format(page=page, total=total), faq_keyboard(page, topics)


@router.message(Command("help"))
async def help_command(message: Message, services: Services) -> None:
    """Handle the /help command by showing the FAQ list."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message):
        return
    text, markup = await faq_page_view(services)
    await message.answer(text, reply_markup=markup)


@router.message(Command("faq"))
async def faq_command(message: Message, services: Services) -> None:
    """Handle the /faq command by showing the FAQ list."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message):
        return
    text, markup = await faq_page_view(services)
    await message.answer(text, reply_markup=markup)


@router.callback_query(F.data == "help")
async def help_callback(callback: CallbackQuery, services: Services) -> None:
    """Show the FAQ list in response to the help button."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.message and callback.from_user:
        text, markup = await faq_page_view(services)
        await safe_edit_message_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data == "noop")
async def noop_callback(callback: CallbackQuery) -> None:
    """Acknowledge a no-op callback without changing anything."""
    await safe_callback_answer(callback)


@router.callback_query(F.data.startswith("faq_page:"))
async def faq_page_callback(callback: CallbackQuery, services: Services) -> None:
    """Show the requested page of the FAQ list."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.message is None or callback.data is None:
        return
    try:
        page = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        page = 1
    text, markup = await faq_page_view(services, page)
    await safe_edit_message_text(callback.message, text, reply_markup=markup)


@router.callback_query(F.data.startswith("faq:"))
async def faq_answer_callback(callback: CallbackQuery, services: Services) -> None:
    """Show the answer for the selected FAQ topic, composed for what is on now.

    A topic that is hidden right now (a stale button from before a protocol was
    switched off) answers «not found», exactly like an unknown one.
    """
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.message is None or callback.data is None:
        return
    parts = callback.data.split(":")
    topic = parts[1] if len(parts) > 1 else ""
    try:
        page = int(parts[2]) if len(parts) > 2 else 1
    except ValueError:
        page = 1
    text = faq_answer(topic, await current_availability(services)) or t("faq_not_found")
    await safe_edit_message_text(callback.message, text, reply_markup=faq_answer_keyboard(page))


@router.message(Command("menu"))
async def menu_command(message: Message, services: Services) -> None:
    """Handle the /menu command by showing the main menu."""
    if message.from_user is None:
        return
    if not await ensure_private_message(message):
        return
    try:
        await services.users.require_approved_or_admin(message.from_user.id)
        await message.answer(
            main_menu_text(message.from_user),
            reply_markup=await main_menu_markup(services, message.from_user.id),
        )
    except Exception as exc:
        await answer_message_error(message, exc)


@router.callback_query(F.data == "menu:main")
async def menu_callback(callback: CallbackQuery, services: Services) -> None:
    """Show the main menu in response to the menu button."""
    if not await ensure_private_callback(callback):
        return
    await safe_callback_answer(callback)
    if callback.from_user is None or callback.message is None:
        return
    try:
        await services.users.require_approved_or_admin(callback.from_user.id)
        await safe_edit_message_text(
            callback.message,
            main_menu_text(callback.from_user),
            reply_markup=await main_menu_markup(services, callback.from_user.id),
        )
    except Exception as exc:
        await answer_callback_error(callback, exc)


@router.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext, services: Services | None = None) -> None:
    """Handle the /cancel command by clearing the current FSM state.

    In an admin wizard it returns to the screen the wizard was started from —
    the same place as that wizard's «Отмена» button; it used to drop the admin
    in the main menu instead.
    """
    if not await ensure_private_message(message):
        return
    data = await state.get_data()
    target = str(data.get("cancel_target") or "")
    await state.clear()
    if target.startswith("admin:") and message.from_user is not None:
        from bot.handlers.callbacks import admin_cancel_view  # late: callbacks imports this module

        try:
            view = await admin_cancel_view(services, message.from_user.id, target)
        except Exception:
            view = None
        if view is not None:
            await message.answer(f"{t('cancel_done')}\n\n{view[0]}", reply_markup=view[1])
            return
    await message.answer(t("cancel_done"), reply_markup=back_to_menu())
