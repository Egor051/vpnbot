"""What the owner of the bot says to its users: the rules, the greeting, the hints, the support contact, the
notices and the FAQ (docs/user-texts.md).

* :data:`SLOTS` is the one list of such texts. A slot is called as its string in the i18n catalogues, which
  is a short neutral placeholder: no rule, contact, promise or name of an app of anybody's there
  (tests/test_user_texts_guard.py). ``faq:<topic>`` is a whole FAQ answer; it has no placeholder, the bot
  puts the answer together itself (bot/protocol_texts.py).
* The owner's own text is a row of ``user_texts`` in ru and in en, in the marks of services/template_text.py.
* :func:`user_text` is the only way to show one, and nothing else calls ``t()`` with a slot. It reads a
  snapshot in memory (:func:`show`), as ``t()`` itself does: :meth:`UserTextService.load` fills it at the
  start, before the first update, and after every write.

The order: the owner's text in the reader's language, the owner's text in the other one — a rule in a foreign
language is better than a placeholder — and the placeholder. A hidden slot is an empty string, and the screen
is put together without it (:func:`paragraphs`).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from i18n import resolve_locale, t
from repositories.user_texts import StoredText, UserTextRepository
from services.protocol_availability import Protocol
from services.template_text import LANGUAGES, fill, fill_html, plain

logger = logging.getLogger(__name__)

HTML, ALERT, BUTTON = "html", "alert", "button"
GROUPS: tuple[str, ...] = ("menu", "keys", "access", "notify", "faq")
# A callback alert (Bot API) and the longest label that still fits a button of a phone.
ALERT_MAX, BUTTON_MAX = 200, 64
# A text that is a message of its own; Telegram takes 4096.
MESSAGE_MAX = 3500
# A text with its marks and the addresses of its links: it is sent back to be copied, in one message. The
# check of a new text and the reader of the table keep to the same number.
RAW_MAX = 4000
FAQ_PREFIX = "faq:"
# These may be left out of a text; without any other one the text would lie or say nothing.
OPTIONAL_PARAMS = frozenset({"name", "noun"})


@dataclass(frozen=True, slots=True)
class Slot:
    """One text of the owner's."""

    id: str
    group: str
    # HTML: with marks. ALERT and BUTTON: plain text, Telegram shows no formatting there.
    kind: str = HTML
    params: tuple[str, ...] = ()
    max_len: int = MESSAGE_MAX
    # The i18n key of «where it is seen».
    where: str = ""
    # The protocol that has to be on for the text to be seen at all.
    protocol: Protocol | None = None
    # False: it is a whole message or an alert, or the rest of the screen says nothing without it.
    can_hide: bool = False

    @property
    def automatic(self) -> bool:
        """A whole FAQ answer: with none of the owner's own the bot puts it together itself."""
        return self.id.startswith(FAQ_PREFIX)

    @property
    def required(self) -> frozenset[str]:
        """The placeholders a text of this slot cannot do without. A whole answer needs none."""
        return frozenset() if self.automatic else frozenset(self.params) - OPTIONAL_PARAMS


# The topics of the FAQ whose whole answer can be the owner's (bot/keyboards/common.FAQ_TOPICS), with the
# protocol that has to be on. `device` is not here: its answer is the slot faq_device already.
_FAQ_ANSWERS: tuple[tuple[str, Protocol | None], ...] = (
    ("connect", None), ("choice", None), ("trouble", None), ("key_statuses", None), ("stats", None), ("expired", None),
    ("revoke_delete", None), ("note_why", None), ("settings", None), ("proxy", None), ("fingerprint", Protocol.XRAY),
    ("mtu", Protocol.AWG), ("server_restart", None), ("security", None), ("support", None),
)

_SLOTS: tuple[Slot, ...] = (
    # 🏠 the main menu
    Slot("menu_greeting", "menu", params=("name",), max_len=300, where="utx_where_menu", can_hide=True),
    Slot("usage_rules", "menu", max_len=2000, where="utx_where_menu", can_hide=True),
    Slot("server_restart_warning", "menu", params=("when",), max_len=500, where="utx_where_menu", can_hide=True),
    # Not to be hidden: the menu cannot be a message without a word.
    Slot("menu_footer", "menu", max_len=700, where="utx_where_menu"),
    # 🔑 keys and subscriptions
    Slot("one_key_one_device", "keys", max_len=500, where="utx_where_keys", can_hide=True),
    Slot("note_create_warning", "keys", max_len=500, where="utx_where_note", can_hide=True),
    Slot("choose_relay_route", "keys", where="utx_where_route"),
    Slot("xhttp_profile_base_desc", "keys", max_len=900, where="utx_where_xhttp", protocol=Protocol.XHTTP, can_hide=True),
    Slot("xhttp_profile_multi_desc", "keys", max_len=900, where="utx_where_xhttp", protocol=Protocol.XHTTP, can_hide=True),
    Slot("xhttp_profile_antisib_desc", "keys", max_len=900, where="utx_where_xhttp", protocol=Protocol.XHTTP, can_hide=True),
    Slot("xray_config_hint", "keys", max_len=500, where="utx_where_key", protocol=Protocol.XRAY, can_hide=True),
    Slot("awg_config_hint", "keys", max_len=500, where="utx_where_key", protocol=Protocol.AWG, can_hide=True),
    Slot("hy2_config_hint", "keys", max_len=500, where="utx_where_key", protocol=Protocol.HYSTERIA2, can_hide=True),
    Slot("bundle_config_hint", "keys", max_len=500, where="utx_where_bundle", can_hide=True),
    Slot("bundle_config_secret_warning", "keys", max_len=500, where="utx_where_bundle", can_hide=True),
    Slot("bundle_marks_legend", "keys", max_len=500, where="utx_where_marks", can_hide=True),
    Slot("rt_key_text", "keys", where="utx_where_rules"),
    # 🚪 access and requests
    Slot("blocked_no_request", "access", where="utx_where_start_blocked"),
    Slot("blocked_request_created", "access", where="utx_where_start_blocked"),
    Slot("blocked_request_pending", "access", where="utx_where_start_blocked"),
    Slot("request_already_processed", "access", where="utx_where_start"),
    Slot("request_created", "access", where="utx_where_start"),
    Slot("request_pending", "access", where="utx_where_start"),
    Slot("request_cooldown", "access", params=("hours", "minutes"), where="utx_where_start"),
    Slot("trial_offer", "access", where="utx_where_trial_offer"),
    Slot("trial_request_submitted", "access", where="utx_where_trial_sent"),
    Slot("trial_request_rejected_notify", "access", where="utx_where_decision"),
    Slot("notify_approved", "access", where="utx_where_decision"),
    Slot("notify_rejected", "access", where="utx_where_decision"),
    Slot("notify_user_blocked", "access", where="utx_where_blocking"),
    Slot("blocked_message", "access", where="utx_where_blocked"),
    Slot("blocked_callback", "access", kind=ALERT, max_len=ALERT_MAX, where="utx_where_blocked_button"),
    # 🔔 notices
    Slot("key_expiry_reminder", "notify", params=("type", "id", "days", "noun"), max_len=1000, where="utx_where_expiry"),
    Slot("key_expired_suspended", "notify", params=("type", "id"), max_len=1000, where="utx_where_expired_off"),
    Slot("key_expired_revoked", "notify", params=("type", "id"), max_len=1000, where="utx_where_expired"),
    Slot("quota_warning", "notify", params=("quota",), max_len=1000, where="utx_where_quota_warning"),
    Slot("quota_ended", "notify", params=("quota",), max_len=1000, where="utx_where_quota_ended"),
    Slot("access_paused", "notify", params=("reason", "what"), max_len=1000, where="utx_where_paused"),
    Slot("access_resumed", "notify", params=("what",), max_len=1000, where="utx_where_resumed"),
    Slot("access_term_changed", "notify", params=("terms",), max_len=1000, where="utx_where_term_changed"),
    Slot("maintenance_default_banner", "notify", max_len=3000, where="utx_where_banner"),
    Slot("maintenance_default_alert", "notify", kind=ALERT, max_len=ALERT_MAX, where="utx_where_banner_button"),
    Slot("maintenance_broadcast_on", "notify", params=("banner",), max_len=500, where="utx_where_maintenance_on"),
    Slot("maintenance_broadcast_off", "notify", where="utx_where_maintenance_off"),
    # ❓ the FAQ: the pieces of the answers the bot puts together…
    Slot("faq_connect_apps_awg", "faq", max_len=300, where="utx_where_faq_connect", protocol=Protocol.AWG, can_hide=True),
    Slot("faq_connect_apps_links", "faq", params=("protocols",), max_len=300, where="utx_where_faq_connect", can_hide=True),
    # Not to be hidden: the next sentence speaks of «the protocol» this one names.
    Slot("faq_trouble_hy2", "faq", max_len=500, where="utx_where_faq_trouble", protocol=Protocol.HYSTERIA2),
    # A whole answer: hidden, it takes its topic out of the list.
    Slot("faq_device", "faq", where="utx_where_faq_device", can_hide=True),
    Slot("btn_faq_device", "faq", kind=BUTTON, max_len=BUTTON_MAX, where="utx_where_faq_button"),
    Slot("faq_security_logs", "faq", max_len=1000, where="utx_where_faq_security", can_hide=True),
    Slot("faq_security_notes", "faq", max_len=1000, where="utx_where_faq_security", can_hide=True),
    Slot("faq_support_contact", "faq", max_len=1000, where="utx_where_faq_support", can_hide=True),
    Slot("faq_support_reply", "faq", max_len=1000, where="utx_where_faq_support", can_hide=True),
    # …and the answers as a whole. Hidden, the topic is not in the list.
    *(Slot(f"{FAQ_PREFIX}{topic}", "faq", params=("when",) if topic == "server_restart" else (), where="utx_where_faq_answer",
           protocol=protocol, can_hide=True) for topic, protocol in _FAQ_ANSWERS),
)
SLOTS: Mapping[str, Slot] = {slot.id: slot for slot in _SLOTS}


def faq_slot(topic: str) -> str:
    """The slot of the whole answer to a FAQ topic."""
    return "faq_device" if topic == "device" else f"{FAQ_PREFIX}{topic}"


# ── the snapshot ─────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class UserTexts:
    """Everything the owner has written: at most two texts per slot, so it cannot grow."""

    texts: Mapping[tuple[str, str], str] = field(default_factory=dict)
    hidden: frozenset[str] = frozenset()

    def own(self, slot_id: str, language: str) -> str | None:
        """The owner's text for a reader of *language*: in it, or else in the other one."""
        for candidate in (language, *LANGUAGES):
            text = self.texts.get((slot_id, candidate))
            if text is not None:
                return text
        return None

    def with_text(self, slot_id: str, language: str, text: str) -> UserTexts:
        """The same texts with one more: how it would be seen, also in a slot that is hidden now."""
        return UserTexts({**self.texts, (slot_id, language): text}, self.hidden - {slot_id})


_shown = UserTexts()
_draft: ContextVar[UserTexts | None] = ContextVar("user_texts_draft", default=None)


def show(texts: UserTexts) -> None:
    """From now on the users read *texts*."""
    global _shown
    _shown = texts


def shown() -> UserTexts:
    """What the users read; inside :func:`drafted`, what the admin is about to save."""
    return _draft.get() or _shown


@contextmanager
def drafted(texts: UserTexts) -> Iterator[None]:
    """The screens of this very task are drawn with *texts*: the preview of a save and its checks."""
    token = _draft.set(texts)
    try:
        yield
    finally:
        _draft.reset(token)


def damaged(slot: Slot, text: str) -> bool:
    """A stored text no check would have let in. What is seen of it is measured apart from its marks: a
    longer one might not be sent at all."""
    if not text.strip() or len(text) > RAW_MAX or any(ord(ch) < 32 and ch != "\n" for ch in text):
        return True
    return len(plain(text) if slot.kind == HTML else text) > slot.max_len


def readable(rows: Sequence[StoredText], hidden: frozenset[str]) -> UserTexts:
    """The snapshot of what is stored. A row that cannot be shown — a slot of another version, an empty
    text, one no check would have let in — is named in the log, and its placeholder is shown."""
    texts: dict[tuple[str, str], str] = {}
    for row in rows:
        slot = SLOTS.get(row.slot)
        if slot is None or row.language not in LANGUAGES:
            logger.warning("user_texts: no text is called %r (%s), it is not shown", row.slot, row.language)
        elif row.text is None:
            continue
        elif damaged(slot, row.text):
            logger.warning("user_texts: the text of %s (%s) is damaged, its placeholder is shown", row.slot, row.language)
        else:
            texts[row.slot, row.language] = row.text
    return UserTexts(texts, frozenset(slot_id for slot_id in hidden if slot_id in SLOTS and SLOTS[slot_id].can_hide))


# ── showing a text ───────────────────────────────────────────────────────────


def is_hidden(slot_id: str) -> bool:
    return slot_id in shown().hidden


def user_text(slot_id: str, **params: object) -> str:
    """The text of a slot for the reader of the current task's locale; '' — hidden, or a whole FAQ answer
    the owner has not written. HTML, but plain for an alert and a button. *params* are HTML already, as
    for :func:`i18n.t`: what comes from outside is escaped by the caller (``format_greeting_name`` is)."""
    slot = SLOTS[slot_id]
    if is_hidden(slot_id):
        return ""
    own = shown().own(slot_id, resolve_locale())
    if own is None:
        return "" if slot.automatic else t(slot_id, **params)
    values = {name: str(value) for name, value in params.items()}
    return fill_html(own, values) if slot.kind == HTML else fill(own, values)


def text_of(key: str, **params: object) -> str:
    """A slot or another key of the catalogues: for a screen whose list holds both."""
    return user_text(key, **params) if key in SLOTS else t(key, **params)


def paragraphs(*parts: str) -> str:
    """The parts of a screen with a blank line between them; a hidden one leaves none."""
    return "\n\n".join(part for part in parts if part)


# ── the service ──────────────────────────────────────────────────────────────


class UserTextService:
    """The stored texts of the owner."""

    def __init__(self, repo: UserTextRepository) -> None:
        self._repo = repo

    async def load(self) -> None:
        """Read everything and show it. The bot's start calls it before the first update."""
        show(readable(await self._repo.texts(), await self._repo.hidden()))
