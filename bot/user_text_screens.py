"""The screens the owner's texts stand on (services/user_texts.py, docs/user-texts.md).

One place draws them for the preview an admin sees before a save and measures them for its check, with
the very functions the users' handlers call. What is not the owner's — a name, a link, a note — is a
sample here: an ordinary one for the preview, the longest there can be for the check.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from bot.access_notifier import NAMES
from bot.availability import FULL_AVAILABILITY, Availability, current_availability
from bot.bundle_choice import members_now, message_length
from bot.bundles import bundle_config_text, bundle_member_label, subscription_backup_host, subscription_host
from bot.formatters import (
    awg_config_text,
    bundle_card_text,
    hysteria2_config_text,
    keys_page_text,
    main_menu_text,
    note_prompt_text,
    xhttp_profile_prompt,
    xray_config_text,
)
from bot.protocol_texts import automatic_faq_answer, faq_answer, faq_topic_applies
from i18n import resolve_locale, t, use_locale
from models.dto import KeyBundle, UserLimits
from models.enums import KeyBundleKind, KeyBundleStatus, QuotaPeriod, SuspendReason
from services.access_view import Stop, quota_text, stop_text, term_text
from services.key_expiry import days_noun_for
from services.key_templates import FACTORY_MEMBERS, BundleTemplate
from services.key_types import TYPE_NAME_MAX
from services.maintenance import MAX_BANNER_LENGTH
from services.notes import MAX_NOTE_LENGTH
from services.protocol_availability import VPN_PROTOCOLS, Protocol
from services.relay import EMPTY_RELAYS, RelaySnapshot
from services.relay_reboot import server_restart_when
from services.routing_admin import PersonRouting
from services.template_text import LANGUAGES
from services.user_texts import FAQ_PREFIX, HTML, SLOTS, faq_slot, paragraphs, user_text
from utils.formatting import GB, code, h, sentence

if TYPE_CHECKING:
    from aiogram.types import User as TgUser

    from bot.container import Services
    from config.settings import Settings

_WHEN = "2026-01-01T12:00:00+00:00"
# The FAQ topic a piece of an answer stands in, by the slot's «where it is seen».
_TOPICS = {"utx_where_faq_connect": "connect", "utx_where_faq_trouble": "trouble", "utx_where_faq_security": "security",
           "utx_where_faq_support": "support"}
_BUNDLE = frozenset({"utx_where_bundle", "utx_where_marks"})


@dataclass(frozen=True, slots=True)
class Place:
    """What the screens are drawn from: the protocols on now, the servers, the address of the subscription."""

    settings: Settings
    available: Availability
    relays: RelaySnapshot
    backup_host: str | None = None


@dataclass(frozen=True, slots=True)
class Sample:
    """What the bot puts in by itself."""

    first_name: str
    link: str
    key_type: str = "XRAY"
    number: int = 177
    days: int = 3
    hours: int = 5
    minutes: int = 40
    note: str = ""
    # The banner an admin types when maintenance is switched on; "" — the slot's own.
    banner: str = ""
    # What a notice of an access names: keys of a type of the admin's own, as many as fit one message.
    key_title: str = "VLESS TCP"
    names: int = 1


# h() makes five characters of «&»: nothing a person can type is longer.
LONGEST = Sample("&" * 64, "x" * 1500, "HYSTERIA2", 10**9, 3650, 9999, 59, "&" * MAX_NOTE_LENGTH, "x" * MAX_BANNER_LENGTH,
                 "&" * TYPE_NAME_MAX, NAMES)


async def current_place(services: Services) -> Place:
    catalog = getattr(services, "relays", None)
    return Place(services.settings, await current_availability(services), catalog.snapshot if catalog is not None else EMPTY_RELAYS,
                 subscription_backup_host(services))


def visible_now(slot_id: str, place: Place) -> bool:
    """Whether what the text is about is switched on: a protocol, the subscriptions, a relay."""
    slot = SLOTS[slot_id]
    if slot.where in _BUNDLE:
        return place.available.bundle_offered
    if slot_id == "choose_relay_route":
        return bool(place.relays.relays)
    if slot_id.startswith(FAQ_PREFIX):
        return faq_topic_applies(slot_id.removeprefix(FAQ_PREFIX), place.available)
    if slot_id == "faq_connect_apps_links":
        return Protocol.XRAY in place.available or Protocol.HYSTERIA2 in place.available
    return slot.protocol is None or slot.protocol in place.available


def whole_answer(slot_id: str) -> str | None:
    """The slot of the whole answer a piece of the FAQ stands in: with one of the owner's own, no piece is seen."""
    topic = _TOPICS.get(SLOTS[slot_id].where)
    return faq_slot(topic) if topic is not None else None


def preview(slot_id: str, place: Place, reader: TgUser) -> str:
    """The screen with the text, as a user reads it in the language of the current locale. *reader*: whose
    name stands on it. What is switched off now is shown as if it were on: its text is there to be read."""
    sample = Sample(reader.first_name, "[Interface]" if SLOTS[slot_id].protocol is Protocol.AWG else "vless://example")
    if not visible_now(slot_id, place):
        place = replace(place, available=FULL_AVAILABILITY)
    return _screens(slot_id, place, sample)[0]


def longest_screen(slot_id: str, place: Place) -> int:
    """How much of one message the longest screen with the text takes, whatever is switched on, in either
    language; of an alert or a button — its characters, as Telegram counts them."""
    plain_text = SLOTS[slot_id].kind != HTML
    # Every protocol, each one alone: a missing one can only bring in a sentence about its absence.
    availabilities = [FULL_AVAILABILITY, *(Availability(frozenset({protocol}), subscription_enabled=True)
                                           for protocol in VPN_PROTOCOLS), place.available]
    longest = 0
    for language in LANGUAGES:
        with use_locale(language):
            for available in availabilities:
                for text in _screens(slot_id, replace(place, available=available), LONGEST, longest=True):
                    longest = max(longest, len(text.encode("utf-16-le")) // 2 if plain_text else message_length(text))
    return longest


def _params(slot_id: str, sample: Sample) -> dict[str, object]:
    """The values of the slot's placeholders where the text is a message of its own."""
    values: dict[str, object] = {
        "type": sample.key_type, "id": sample.number, "days": sample.days, "noun": days_noun_for(resolve_locale(), sample.days),
        **_access_params(sample),
        "hours": sample.hours, "minutes": sample.minutes, "banner": sample.banner or user_text("maintenance_default_banner"), "when": server_restart_when(),
    }
    return {name: values[name] for name in SLOTS[slot_id].params}


def _access_params(sample: Sample) -> dict[str, object]:
    """Of the notices of bot/access_notifier.py: a key, or as many as one notice names."""
    now = datetime.fromisoformat(_WHEN)
    back = now + timedelta(days=sample.days)
    names = [f"{h(sample.key_title)} #{sample.number}"] * sample.names
    limits = UserLimits(1, quota_bytes=100 * GB, quota_period=QuotaPeriod.MONTH, period_started_at=_WHEN, used_down_bytes=82 * GB)
    return {
        "quota": quota_text(limits, now), "reason": sentence(stop_text(Stop(SuspendReason.USER_PAUSED, back), now)),
        "what": ", ".join(names), "terms": "\n".join(f"• {name}: {term_text((back.isoformat(),), now)}" for name in names),
    }


def _bundle(sample: Sample) -> KeyBundle:
    return KeyBundle(
        id=1, user_id=1, label=f"sub-{sample.number}", note=sample.note or None, status=KeyBundleStatus.ACTIVE,
        token="sample",  # noqa: S106 - a sample
        created_at=_WHEN,
        updated_at=_WHEN, revoked_at=None, deleted_at=None, display_no=sample.number, kind=KeyBundleKind.EXTENDED)


def _bundle_screens(place: Place, sample: Sample, *, longest: bool) -> list[str]:
    settings = place.settings
    if settings.subscription_public_port <= 0 or not subscription_host(settings):  # no address yet: a sample one
        settings = replace(settings, subscription_public_port=443, hysteria2_sni="vpn.example.com")
    bundle = _bundle(sample)
    routing = PersonRouting(on=True, russia=True) if longest else None
    screen = bundle_config_text(bundle, settings, place.available, backup_host=place.backup_host or ("relay.example.com" if longest else None),
                                routing=routing)
    if not longest:
        return [screen]
    # The screen right after a creation has the card and every key above the very same link.
    template = BundleTemplate(id=0, name="", slug="extended", kind="extended", members=FACTORY_MEMBERS["extended"])
    keys = "\n".join(f"• {h(bundle_member_label(member))} #{sample.number}"
                     for member in members_now(template, place.available, place.relays))
    return [paragraphs(t("bundle_created_title"), bundle_card_text(bundle, viewer_user_id=1), f"{t('bundle_composition')}:\n{keys}", screen)]


def _screens(slot_id: str, place: Place, sample: Sample, *, longest: bool = False) -> list[str]:
    """Every screen the slot is seen on, the one for a preview first; the locale and the owner's texts are
    the current ones."""
    slot = SLOTS[slot_id]
    if slot.where == "utx_where_menu":
        reader = cast("TgUser", SimpleNamespace(id=1, first_name=sample.first_name, username=None))
        return [main_menu_text(reader)]
    if slot_id == "one_key_one_device":
        cards: list[Any] = [_bundle(sample)] * 5
        return [paragraphs(user_text(slot_id), t("choose_key_type")), *([keys_page_text(cards, 0, viewer_user_id=1)] if longest else [])]
    if slot_id == "note_create_warning":
        return [note_prompt_text()]
    if slot.where == "utx_where_xhttp":
        return [xhttp_profile_prompt()]
    if slot.where == "utx_where_key":
        config = {"xray_config_hint": xray_config_text, "hy2_config_hint": hysteria2_config_text, "awg_config_hint": awg_config_text}
        return [config[slot_id](code(sample.link))]
    if slot.where in _BUNDLE:
        return _bundle_screens(place, sample, longest=longest)
    if slot.where in _TOPICS:
        # The answer with this piece in it, also while the owner's whole answer stands in its place.
        return [automatic_faq_answer(_TOPICS[slot.where], place.available)]
    if slot.automatic:
        topic = slot_id.removeprefix(FAQ_PREFIX)
        answers = [faq_answer(topic, place.available) or ""]
        return [*answers, automatic_faq_answer(topic, place.available)] if longest else answers
    if slot_id == "maintenance_default_banner":
        banner = user_text(slot_id)
        return [banner, user_text("maintenance_broadcast_on", banner=banner)]
    return [user_text(slot_id, **_params(slot_id, sample))]
