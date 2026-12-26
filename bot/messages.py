
import asyncio
import hashlib
import logging
import re
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from typing import Any

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, InaccessibleMessage, InlineKeyboardMarkup, Message

from bot.details import place_details, split_details
from models.dto import VpnKey
from i18n import t
from services.auto_refresh import RefreshBackoff
from services.notices import with_ok
from utils.formatting import h, html_to_plain_text, pre
from utils.qr import QrPayloadTooLarge, render_config_qr

logger = logging.getLogger(__name__)

MAX_TEXT_CONFIG_LEN = 3500
TELEGRAM_TEXT_LIMIT = 4096
# answerCallbackQuery: "Text of the notification ... 0-200 characters".
CALLBACK_ANSWER_LIMIT = 200
_ELLIPSIS = "…"
AWG_CONFIG_FILENAME = "awg.conf"
_AWG_GENERATED_NAME_RE = re.compile(r"^awg_[A-Za-z0-9]{5}$")

# Upper bound on how long a one-shot, user-facing edit (``safe_edit_message_text``)
# will wait on a Telegram 429 (``TelegramRetryAfter.retry_after``) before retrying.
# This path runs inline with a human waiting on a button tap, so the clamp is
# deliberately short: a pathologically large ``retry_after`` must not make the
# user stare at a frozen UI. A larger value is clamped to this and the edit is
# retried once.
_MAX_REFRESH_RETRY_AFTER = 5.0

# FSM data keys used to track the config messages most recently delivered to the
# user. The message ids let us delete them when the user taps another button, and
# the entity id/kind let the "show config" button avoid sending them twice.
#
# ``_CONFIG_DOC_MSG_KEY`` holds a LIST of ids, not one: a single tap on «Конфиг»
# now delivers a config *and* its QR code, and the two have to disappear together
# — a QR outliving the config it encodes (or vice versa) is exactly the split-brain
# this tracking exists to prevent. Everything downstream (the cleanup middleware,
# the duplicate-send guard) is unchanged and still drives off these same keys.
#
# ``_CONFIG_DOC_KIND_KEY`` namespaces the tracked id. Keys and bundles number out
# of two independent id spaces, so key #10 and bundle #10 both exist; without the
# kind, a tracked key config would make the bundle screen's «Конфиг» believe its
# own config was already on screen and silently skip it. The two «Конфиг» buttons
# are the cleanup middleware's exemptions, so that stale-state window is reachable
# by scrolling back to an older bundle card and tapping it.
#
# ``_CONFIG_DOC_DIGEST_KEY`` is a SHA-256 of the payload the QR encodes (never the
# payload itself — it is a credential). The id says "a QR for this key is on
# screen"; the digest says "a QR of THIS link", which is what the duplicate-send
# guard has to know once a link can change over time (a bundle child's rotating
# spiderX, XRAY_SPIDER_X_ROTATION_HOURS).
_CONFIG_DOC_MSG_KEY = "config_doc_msg_id"
_CONFIG_DOC_KEY_KEY = "config_doc_key_id"
_CONFIG_DOC_KIND_KEY = "config_doc_kind"
_CONFIG_DOC_DIGEST_KEY = "config_doc_digest"

# Values for the ``kind`` discriminator above.
CONFIG_DOC_KIND_KEY = "key"
CONFIG_DOC_KIND_BUNDLE = "bundle"
# The QR of the routing rules for a single key: not a second copy of the key's own.
CONFIG_DOC_KIND_ROUTING = "routing"


async def remember_config_document(
    state: FSMContext,
    *,
    key_id: int,
    message_ids: Sequence[int],
    kind: str = CONFIG_DOC_KIND_KEY,
    payload: str | None = None,
) -> None:
    """Record the just-sent config message(s) so they can be reused/cleaned up later.

    ``message_ids`` is every message that tap put on screen for this config — the
    ``.conf`` document and/or the QR photo — in send order. They are tracked as one
    unit and :func:`discard_config_document` removes them as one unit. ``payload``
    (what the QR encodes) is kept only as a digest, for
    :func:`config_document_matches`.
    """
    await state.update_data(
        {
            _CONFIG_DOC_MSG_KEY: list(message_ids),
            _CONFIG_DOC_KEY_KEY: key_id,
            _CONFIG_DOC_KIND_KEY: kind,
            _CONFIG_DOC_DIGEST_KEY: _payload_digest(payload) if payload is not None else None,
        }
    )


def _payload_digest(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def config_document_matches(state: FSMContext, payload: str) -> bool:
    """Whether the tracked config messages encode exactly *payload*.

    Meant to refine a positive :func:`config_document_present`: a link that
    changed since it was sent (a rotating spiderX crossed its switch) is not a
    duplicate, and the caller replaces the old QR. State recorded without a digest
    keeps the old answer — "present" — rather than resending on every tap.
    """
    data = await state.get_data()
    stored = data.get(_CONFIG_DOC_DIGEST_KEY)
    return stored is None or stored == _payload_digest(payload)


async def config_document_present(state: FSMContext, key_id: int, kind: str = CONFIG_DOC_KIND_KEY) -> bool:
    """Return whether config messages for ``key_id`` of ``kind`` are currently on screen."""
    data = await state.get_data()
    if data.get(_CONFIG_DOC_KEY_KEY) != key_id:
        return False
    if data.get(_CONFIG_DOC_KIND_KEY, CONFIG_DOC_KIND_KEY) != kind:
        return False
    return bool(_tracked_message_ids(data))


async def discard_config_document(state: FSMContext, bot: Bot, chat_id: int) -> None:
    """Delete every tracked config message (if any) and forget them."""
    data = await state.get_data()
    msg_ids = _tracked_message_ids(data)
    if not msg_ids:
        return
    for msg_id in msg_ids:
        # One failed delete (already gone, too old to delete) must not orphan the
        # rest of the group — the whole point is that they vanish together.
        with suppress(Exception):
            await bot.delete_message(chat_id=chat_id, message_id=msg_id)
    await state.update_data(
        {
            _CONFIG_DOC_MSG_KEY: None,
            _CONFIG_DOC_KEY_KEY: None,
            _CONFIG_DOC_KIND_KEY: None,
            _CONFIG_DOC_DIGEST_KEY: None,
        }
    )


def _tracked_message_ids(data: Mapping[str, Any]) -> list[int]:
    """Normalise the tracked ids out of FSM data, tolerating a bare int."""
    raw = data.get(_CONFIG_DOC_MSG_KEY)
    if raw is None:
        return []
    if isinstance(raw, int):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return [int(item) for item in raw if item is not None]
    return []


# Filename on the QR photo upload. Telegram never shows it for a photo, so this is
# not a caption by another name — the QR is delivered with no caption and no
# accompanying text, identically for every key type.
_QR_FILENAME = "config-qr.png"


async def send_config_with_qr(
    message: Message | InaccessibleMessage | None,
    state: FSMContext,
    *,
    entity_id: int,
    qr_content: str,
    document: BufferedInputFile | None = None,
    kind: str = CONFIG_DOC_KIND_KEY,
) -> list[int]:
    """Deliver a config's own message(s) plus its QR code, tracked as one unit.

    ``qr_content`` must be verbatim what the user pastes into a client — the AWG
    ``.conf`` body, a ``vless://``/``hysteria2://`` URI, a bundle sub-URL. Passing
    the same string that is rendered/attached elsewhere is what keeps the QR and
    the text from ever drifting apart.

    ``document`` is the optional config file (AWG only today); protocols whose
    config is a single URI pass ``None`` and get the QR alone. Whatever is sent is
    registered with :func:`remember_config_document`, so the cleanup middleware
    removes it on the user's next tap — one trigger, one delete path, every type.

    A QR that cannot be rendered is logged and skipped, never truncated: the user
    still gets the config itself, which is the part they cannot connect without.
    """
    if message is None or isinstance(message, InaccessibleMessage):
        return []
    sent_ids: list[int] = []
    if document is not None:
        sent = await message.answer_document(document)
        sent_ids.append(sent.message_id)
    try:
        # Encoding and PNG compression are CPU work: off the event loop.
        png = await asyncio.to_thread(render_config_qr, qr_content)
    except (QrPayloadTooLarge, ValueError):
        # Never log ``qr_content`` — every payload here is a live credential.
        logger.warning(
            "Skipping config QR: payload of %d bytes could not be encoded",
            len(qr_content.encode("utf-8")),
            exc_info=True,
        )
    else:
        qr_message = await message.answer_photo(BufferedInputFile(png, filename=_QR_FILENAME))
        sent_ids.append(qr_message.message_id)
    if sent_ids:
        await remember_config_document(
            state, key_id=entity_id, message_ids=sent_ids, kind=kind, payload=qr_content
        )
    return sent_ids


async def safe_edit_message_text(
    message: Message | InaccessibleMessage | None,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> bool:
    if message is None or isinstance(message, InaccessibleMessage):
        return False
    text = cap_telegram_html(text)
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramRetryAfter as exc:
        # Telegram 429: wait the server-provided back-off (clamped to
        # ``_MAX_REFRESH_RETRY_AFTER`` so a pathological value cannot stall the
        # caller) and retry the edit exactly once. If the flood persists we leave
        # the message untouched and report "not applied" rather than re-posting a
        # fresh message — a transient flood must not orphan a duplicate card. For
        # the panel's first render the auto-refresh loop (which also honours 429)
        # will fill the original message in within ~1s.
        await sleep(min(exc.retry_after, _MAX_REFRESH_RETRY_AFTER))
        try:
            await message.edit_text(text, reply_markup=reply_markup)
        except TelegramRetryAfter:
            logger.debug("edit still rate-limited after retry; leaving message unchanged")
            return False
        except TelegramBadRequest as retry_exc:
            return await _safe_edit_outcome(retry_exc, message, text, reply_markup)
    except TelegramBadRequest as exc:
        return await _safe_edit_outcome(exc, message, text, reply_markup)
    return True


async def _safe_edit_outcome(
    exc: TelegramBadRequest,
    message: Message,
    text: str,
    reply_markup: InlineKeyboardMarkup | None,
) -> bool:
    """Map a failed :func:`safe_edit_message_text` edit to its boolean result.

    ``message is not modified`` means the content is already on screen, so the
    edit is a no-op (``False``). An edit-unavailable error means the message can
    no longer be edited, so the content is re-posted as a fresh message
    (``True``). Anything else is unexpected and re-raised. This mirrors the
    inline branches the function used to carry; it is *not*
    :func:`_refresh_edit_outcome`, which has the opposite semantics (not-modified
    keeps the card alive, unavailable stops the loop without re-posting).
    """
    if _is_message_not_modified(exc):
        return False
    if _is_edit_unavailable(exc):
        await message.answer(text, reply_markup=reply_markup)
        return True
    raise exc


def message_target_key(message: Message | InaccessibleMessage | None) -> tuple[int, int] | None:
    """Return a stable ``(chat_id, message_id)`` key for a message, or ``None``.

    Used to track per-message background work (e.g. the server-status auto-refresh
    loop) so it can be started and cancelled from different handlers.
    """
    if message is None:
        return None
    return (message.chat.id, message.message_id)


async def edit_message_for_refresh(
    message: Message | InaccessibleMessage | None,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Edit a message in place for an auto-refresh loop (services/auto_refresh.py).

    * ``True`` — the card is still there: edited, or its content is byte-for-byte
      the same (Telegram's «message is not modified» is no error for a periodic
      refresh: nothing changed, keep going).
    * ``False`` — the card is gone for this loop, which stops: the message was
      deleted or can no longer be edited, any other refusal of THIS edit (a Bad
      Request would repeat identically on every tick), the chat blocked the bot or
      is gone. Never re-posts: an abandoned card is not resurrected on every tick.
    * :class:`~services.auto_refresh.RefreshBackoff` — Telegram's flood control
      (HTTP 429): the loop waits the ``retry_after`` it names, in full, and goes on.
    * anything else (the network, a Telegram 5xx) propagates: a transient failure
      the loop skips.
    """
    if message is None or isinstance(message, InaccessibleMessage):
        return False
    return await _refresh_edit(message.edit_text(cap_telegram_html(text), reply_markup=reply_markup))


async def edit_by_id_for_refresh(
    bot: Any, chat_id: int, message_id: int, text: str, *, reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """:func:`edit_message_for_refresh` of a message known by its ids only (a run the bot
    follows on after its restart)."""
    return await _refresh_edit(
        bot.edit_message_text(cap_telegram_html(text), chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)
    )


async def _refresh_edit(edit: Awaitable[Any]) -> bool:
    try:
        await edit
    except TelegramRetryAfter as exc:
        raise RefreshBackoff(exc.retry_after) from exc
    except TelegramBadRequest as exc:
        return _refresh_edit_outcome(exc)
    except (TelegramForbiddenError, TelegramNotFound, TelegramUnauthorizedError) as exc:
        logger.info("live refresh: the chat cannot be edited any more (%s); the panel stops", exc)
        return False
    return True


def _refresh_edit_outcome(exc: TelegramBadRequest) -> bool:
    """A refused refresh edit: «card alive» (``True``) only for «message is not
    modified»; every other Bad Request stops the loop (``False``)."""
    if _is_message_not_modified(exc):
        return True
    if not _is_edit_unavailable(exc):
        logger.warning("live refresh: Telegram refused the edit (%s); the panel stops", exc)
    return False


def cap_callback_answer_text(text: str) -> str:
    """*text* cut to the 200 characters answerCallbackQuery accepts.

    Telegram refuses a longer notification outright (MESSAGE_TOO_LONG), so the
    user saw nothing. Counted in UTF-16 code units — never more than code points,
    so the cap holds whichever unit Telegram counts.
    """
    if _utf16_len(text) <= CALLBACK_ANSWER_LIMIT:
        return text
    budget = CALLBACK_ANSWER_LIMIT - _utf16_len(_ELLIPSIS)
    kept: list[str] = []
    used = 0
    for char in text:
        width = _utf16_len(char)
        if used + width > budget:
            break
        kept.append(char)
        used += width
    return "".join(kept).rstrip() + _ELLIPSIS


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


# The callbacks this process has answered, while they are being handled (weak: an entry goes
# with its callback). Telegram shows only the first answer.
_ANSWERED: weakref.WeakValueDictionary[int, Any] = weakref.WeakValueDictionary()


def callback_answered(callback: CallbackQuery) -> bool:
    """*callback* has had its one answer: another alert would never be seen."""
    return _ANSWERED.get(id(callback)) is callback


async def safe_callback_answer(
    callback: CallbackQuery,
    text: str | None = None,
    *,
    show_alert: bool | None = None,
    url: str | None = None,
    cache_time: int | None = None,
) -> bool:
    details = ""
    if text:
        text, details = split_details(text)
        text = cap_callback_answer_text(text)
    try:
        await callback.answer(text=text, show_alert=show_alert, url=url, cache_time=cache_time)
    except TelegramBadRequest as exc:
        if is_stale_callback_query_error(exc):
            logger.debug("Ignoring stale Telegram callback query answer: %s", exc)
            return False
        logger.warning("Telegram callback query answer failed", exc_info=True)
        raise
    with suppress(TypeError):  # a test's stub without weak references
        _ANSWERED[id(callback)] = callback
    if details:
        await _send_details(callback, details)
    return True


async def _send_details(callback: CallbackQuery, details: str) -> None:
    """The technical details of an alert, which has no room for them: a message of their own.

    The alert is already shown, so a failure here is logged and nothing else."""
    bot = getattr(callback, "bot", None)
    if bot is None or callback.from_user is None:
        return
    try:
        await bot.send_message(callback.from_user.id, details, reply_markup=with_ok())
    except TelegramAPIError as exc:
        logger.warning("The technical details of an alert were not sent: %s", exc)


async def send_awg_config(
    message: Message | InaccessibleMessage | None,
    *,
    title: str,
    config_text: str,
    filename: str = AWG_CONFIG_FILENAME,
    reply_markup: InlineKeyboardMarkup | None = None,
    edit_text: bool = False,
    send_document: bool = True,
) -> None:
    if message is None or isinstance(message, InaccessibleMessage):
        return
    if len(config_text) <= MAX_TEXT_CONFIG_LEN:
        text = cap_telegram_html(f"<b>{h(title)}</b>\n\n{pre(config_text)}")
        if edit_text:
            await safe_edit_message_text(message, text, reply_markup=reply_markup)
        else:
            await message.answer(text, reply_markup=reply_markup)
        document_reply_markup = None
        document_caption = cap_telegram_html(f"{h(title)}\n{t('config_file_caption', name=h(filename))}", limit=1024)
    else:
        text = cap_telegram_html(f"{h(title)}\n{t('config_sent_as_file')}")
        if edit_text:
            await safe_edit_message_text(message, text, reply_markup=reply_markup)
        else:
            await message.answer(text, reply_markup=reply_markup)
        document_reply_markup = None
        document_caption = text

    if not send_document and len(config_text) <= MAX_TEXT_CONFIG_LEN:
        return

    document = BufferedInputFile(config_text.encode("utf-8"), filename=filename)
    await message.answer_document(
        document,
        caption=document_caption,
        disable_content_type_detection=False,
        reply_markup=document_reply_markup,
    )


async def send_html_or_plain(
    bot: Bot, chat_id: int, text: str, *, reply_markup: InlineKeyboardMarkup | None = None
) -> None:
    """Send an HTML message; if Telegram cannot parse its HTML, send it again as
    plain text (tags dropped, entities decoded) so it still arrives.

    For messages that carry text from outside (list and feed names, fetch
    errors): one stray ``<`` or ``&`` the formatter missed made Telegram refuse
    the whole message. Any other error is raised as before.
    """
    try:
        await bot.send_message(chat_id, text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "can't parse entities" not in str(exc).lower():
            raise
        logger.warning("Message to chat %d had broken HTML; resending it as plain text", chat_id)
        await bot.send_message(chat_id, html_to_plain_text(text), parse_mode=None, reply_markup=reply_markup)


async def add_ok(bot: Bot, chat_id: int, message_id: int) -> None:
    """«✅ Ок» under a message that is already sent. Not the bot's own (an admin's announcement) or
    deleted: Telegram refuses, and there is nothing to do."""
    try:
        await bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=with_ok())
    except TelegramAPIError as exc:
        logger.debug("No «Ок» under message %d of chat %d: %s", message_id, chat_id, exc)


def awg_config_filename(key: VpnKey) -> str:
    label = key.email_label or str(key.public_payload.get("email_label") or "")
    if _AWG_GENERATED_NAME_RE.fullmatch(label):
        return f"{label}.conf"
    return AWG_CONFIG_FILENAME


def cap_telegram_html(text: str, limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    # The technical details take what room is left; without any, the message itself is cut.
    text = place_details(text, limit=limit)
    if len(text) <= limit:
        return text
    suffix = "\n" + t("message_truncated_suffix")
    if limit <= len(suffix):
        return suffix[-limit:]
    raw_limit = limit - len(suffix)
    cut = text.rfind("\n", 0, raw_limit)
    if cut < raw_limit // 2:
        cut = raw_limit
    snippet = text[:cut].rstrip()
    last_lt = snippet.rfind("<")
    last_gt = snippet.rfind(">")
    if last_lt > last_gt:
        snippet = snippet[:last_lt].rstrip()
    snippet = _trim_partial_entity(snippet)
    closing = _closing_tags(snippet)
    if len(snippet) + len(closing) + len(suffix) > limit:
        snippet = snippet[: max(limit - len(closing) - len(suffix), 0)].rstrip()
        last_lt = snippet.rfind("<")
        last_gt = snippet.rfind(">")
        if last_lt > last_gt:
            snippet = snippet[:last_lt].rstrip()
        snippet = _trim_partial_entity(snippet)
        closing = _closing_tags(snippet)
    return snippet + closing + suffix


def _trim_partial_entity(text: str) -> str:
    """Drop a trailing HTML entity that was cut in half (e.g. ``&amp;`` -> ``&am``).

    Only a short dangling ``&...`` with no terminating ``;`` is removed, so a
    bare ampersand earlier in the text is left untouched.
    """
    amp = text.rfind("&")
    if amp == -1 or ";" in text[amp:]:
        return text
    if len(text) - amp <= 10:  # max length of a real entity (&#x1F600; etc.)
        return text[:amp].rstrip()
    return text


def _closing_tags(text: str) -> str:
    # Telegram-supported simple tags emitted by the formatters. ``<a>`` is
    # intentionally omitted: it carries attributes (``<a href=...>``) so it
    # cannot match this pattern, and no formatter currently emits links.
    stack: list[str] = []
    for match in re.finditer(r"</?(b|i|u|s|code|pre|blockquote)>", text):
        tag = match.group(1)
        if match.group(0).startswith("</"):
            if tag in stack:
                stack.pop(len(stack) - 1 - stack[::-1].index(tag))
            continue
        stack.append(tag)
    return "".join(f"</{tag}>" for tag in reversed(stack))


def _is_message_not_modified(exc: TelegramBadRequest) -> bool:
    return "message is not modified" in str(exc).lower()


def _is_edit_unavailable(exc: TelegramBadRequest) -> bool:
    message = str(exc).lower()
    return any(
        text in message
        for text in (
            "message to edit not found",
            "message can't be edited",
            "there is no text in the message to edit",
            "message is not found",
        )
    )


def is_stale_callback_query_error(exc: Exception) -> bool:
    if not isinstance(exc, TelegramBadRequest):
        return False
    message = str(exc).lower()
    return any(
        text in message
        for text in (
            "query is too old",
            "response timeout expired",
            "query id is invalid",
        )
    )
