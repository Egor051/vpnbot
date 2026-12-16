
"""Publish the bot's slash-command menu to Telegram via set_my_commands.

The handlers themselves already enforce authorization; these scopes only control
which commands Telegram *suggests* in the client's command menu. Regular users
see the public commands; superadmins additionally see the admin/WARP commands in
their own chat (BotCommandScopeChat) so privileged commands never leak into the
public menu. Moderators get ``/moderator`` the same way: when the role is given
or taken (``publish_moderator_commands`` / ``clear_moderator_commands``) and, at
startup, for every current moderator (``publish_moderator_menus``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.types import BotCommand, BotCommandScopeChat, BotCommandScopeDefault

from config.settings import Settings
from i18n import t, use_locale

logger = logging.getLogger(__name__)

# Startup publication of the moderators' menus: one keyset page at a time, and a
# pause between moderators. Each moderator costs three set_my_commands calls, so
# 0.2 s keeps the bot near 15 calls a second, under Telegram's ~30/s.
_MODERATOR_PAGE = 50
_MODERATOR_PAUSE_SECONDS = 0.2
# A flood-control answer is waited out once, up to this long; longer, or twice,
# and the rest is left for the next start (the role change publishes it anyway).
_MAX_FLOOD_WAIT_SECONDS = 30

# Locales we publish localized menus for, in addition to the bot's configured
# default locale (set without a language_code as the universal fallback).
_MENU_LOCALES: tuple[str, ...] = ("ru", "en")

# Public, user-facing commands: (command name, description i18n key).
_USER_COMMANDS: tuple[tuple[str, str], ...] = (
    ("start", "cmd_desc_start"),
    ("menu", "cmd_desc_menu"),
    ("settings", "cmd_desc_settings"),
    ("help", "cmd_desc_help"),
    ("faq", "cmd_desc_faq"),
    ("cancel", "cmd_desc_cancel"),
)

# Superadmin-only commands, appended after the public ones in the admin scope.
_ADMIN_COMMANDS: tuple[tuple[str, str], ...] = (
    ("admin", "cmd_desc_admin"),
    ("moderator", "cmd_desc_moderator"),
    ("warp_split_list", "cmd_desc_warp_split_list"),
    ("warp_split_add", "cmd_desc_warp_split_add"),
    ("warp_split_del", "cmd_desc_warp_split_del"),
    ("warp_split_reload", "cmd_desc_warp_split_reload"),
)


# Moderator commands, appended after the public ones in a moderator's chat scope.
_MODERATOR_COMMANDS: tuple[tuple[str, str], ...] = (("moderator", "cmd_desc_moderator"),)


def _render(commands: tuple[tuple[str, str], ...], locale: str) -> list[BotCommand]:
    """Build BotCommand objects with descriptions rendered in the given locale."""
    with use_locale(locale):
        return [BotCommand(command=name, description=t(key)) for name, key in commands]


async def setup_bot_commands(bot: Bot, settings: Settings) -> None:
    """Publish the command menu to Telegram. Never raises — a failed sync is logged.

    The menu still works without this (commands can always be typed); it only adds
    the in-client suggestions. Failures must not block bot startup.
    """
    default_locale = settings.bot_language
    admin_commands = _USER_COMMANDS + _ADMIN_COMMANDS
    try:
        # Public menu: language-agnostic fallback in the configured default locale,
        # plus explicit ru/en variants so localized clients see native descriptions.
        await bot.set_my_commands(_render(_USER_COMMANDS, default_locale), scope=BotCommandScopeDefault())
        for locale in _MENU_LOCALES:
            await bot.set_my_commands(
                _render(_USER_COMMANDS, locale),
                scope=BotCommandScopeDefault(),
                language_code=locale,
            )

        # Admin menu: scoped per superadmin chat so the privileged commands never
        # appear for regular users. Telegram resolves the chat scope ahead of the
        # default one, preferring the language_code match when present.
        for admin_id in settings.admin_ids:
            await _publish_admin_scope(bot, default_locale, admin_id)
        logger.info(
            "Published bot command menu (%d public, %d admin commands for %d admin(s))",
            len(_USER_COMMANDS),
            len(admin_commands),
            len(settings.admin_ids),
        )
    except Exception:
        # Publishing the menu is best-effort and must never block startup: swallow every
        # error (Telegram API/network as well as e.g. a missing i18n key) and log it.
        logger.warning("Failed to publish bot command menu to Telegram", exc_info=True)


async def _publish_chat_scope(
    bot: Bot, default_locale: str, chat_id: int, commands: tuple[tuple[str, str], ...]
) -> None:
    scope = BotCommandScopeChat(chat_id=chat_id)
    await bot.set_my_commands(_render(commands, default_locale), scope=scope)
    for locale in _MENU_LOCALES:
        await bot.set_my_commands(
            _render(commands, locale),
            scope=scope,
            language_code=locale,
        )


async def _publish_admin_scope(bot: Bot, default_locale: str, admin_id: int) -> None:
    await _publish_chat_scope(bot, default_locale, admin_id, _USER_COMMANDS + _ADMIN_COMMANDS)


async def _publish_moderator_scope(bot: Bot, default_locale: str, user_id: int) -> None:
    await _publish_chat_scope(bot, default_locale, user_id, _USER_COMMANDS + _MODERATOR_COMMANDS)


async def _clear_chat_scope(bot: Bot, chat_id: int) -> None:
    """Drop a chat's own menu (every language variant): the default menu applies again."""
    scope = BotCommandScopeChat(chat_id=chat_id)
    await bot.delete_my_commands(scope=scope)
    for locale in _MENU_LOCALES:
        await bot.delete_my_commands(scope=scope, language_code=locale)


async def publish_admin_commands(bot: Bot, settings: Settings, admin_id: int) -> None:
    """Give one new superadmin (a successful install claim) the admin menu now.

    Same best-effort contract as setup_bot_commands: never raises.
    """
    try:
        await _publish_admin_scope(bot, settings.bot_language, admin_id)
    except Exception:
        logger.warning("Failed to publish the admin command menu for a new superadmin", exc_info=True)


async def publish_moderator_commands(bot: Bot, settings: Settings, user_id: int) -> None:
    """Give a new moderator the ``/moderator`` menu now. Never raises."""
    if user_id in settings.admin_ids:
        return  # a superadmin keeps the admin menu, which already has /moderator
    try:
        await _publish_moderator_scope(bot, settings.bot_language, user_id)
    except Exception:
        logger.warning("Failed to publish the moderator command menu for user %s", user_id, exc_info=True)


async def clear_moderator_commands(bot: Bot, settings: Settings, user_id: int) -> None:
    """Take the ``/moderator`` menu back (role removed or user blocked). Never raises."""
    if user_id in settings.admin_ids:
        return
    try:
        await _clear_chat_scope(bot, user_id)
    except Exception:
        logger.warning("Failed to remove the moderator command menu of user %s", user_id, exc_info=True)


async def publish_moderator_menus(
    bot: Bot,
    settings: Settings,
    list_moderator_ids_after: Callable[[int, int], Awaitable[list[int]]],
) -> int:
    """Publish the moderator menu for every current moderator, at startup.

    Paged by user id, with a pause between moderators to stay under Telegram's
    flood limits; one flood-control answer is waited out (up to
    ``_MAX_FLOOD_WAIT_SECONDS``), a second one stops the pass. Returns how many
    menus were published. Never raises: a failure is logged and the role change
    publishes the menu again anyway.
    """
    published = 0
    last_seen = 0
    waited = False
    try:
        while True:
            page = await list_moderator_ids_after(last_seen, _MODERATOR_PAGE)
            if not page:
                break
            for user_id in page:
                last_seen = user_id
                if user_id in settings.admin_ids:
                    continue
                try:
                    try:
                        await _publish_moderator_scope(bot, settings.bot_language, user_id)
                    except TelegramRetryAfter as exc:
                        if waited or exc.retry_after > _MAX_FLOOD_WAIT_SECONDS:
                            raise
                        waited = True
                        await asyncio.sleep(exc.retry_after)
                        await _publish_moderator_scope(bot, settings.bot_language, user_id)
                except TelegramRetryAfter as exc:
                    logger.warning(
                        "Moderator menus: flood control (retry_after=%ss); %d published, the rest at the next start",
                        exc.retry_after, published,
                    )
                    return published
                except (TelegramBadRequest, TelegramForbiddenError):
                    # This chat alone (e.g. a moderator who never opened the bot): the
                    # others still get their menu, and so does this one at its next role change.
                    logger.warning("Moderator menu not published for user %s; going on", user_id, exc_info=True)
                else:
                    published += 1
                await asyncio.sleep(_MODERATOR_PAUSE_SECONDS)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Failed to publish the moderator command menus (%d done)", published, exc_info=True)
        return published
    if published:
        logger.info("Published the moderator command menu for %d moderator(s)", published)
    return published
