"""«Выберите вид подписки»: the templates a user may pick, each with its description
(docs/key-templates.md).

One builder for the user's screen, for the preview an admin sees before saving a
description, and for the length check of that save (services/key_templates_admin.py), so the
three cannot disagree. Everything on it is counted from what each template would hold now:

* a template shows the admin's description in the reader's language, else the automatic one:
  the kind's text for an untouched seeded template, the protocols of its members otherwise;
* relays: one note under all of them when every template goes through the same ones, a line
  under each when they differ, nothing for a template without a relay. «Каждый ключ» is only
  said when every key really has a copy through every relay named.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from bot.availability import Availability, current_availability
from bot.container import Services
from bot.formatters import create_type_label
from bot.messages import TELEGRAM_TEXT_LIMIT
from bot.protocol_texts import bundle_kind_description, bundle_kinds
from i18n import t, use_locale
from models.enums import KeyBundleKind
from services.key_bundles import BundleMember, member_name, member_protocol, template_composition
from services.key_templates import FACTORY_MEMBERS, BundleTemplate
from services.protocol_availability import Protocol
from services.relay import EMPTY_RELAYS, RelaySnapshot, basic_visible_child
from services.template_text import LANGUAGES, own_description, template_title, to_html
from utils.formatting import h

_TAG_RE = re.compile(r"<[^>]*>")
_PROTOCOL_LABELS: dict[Protocol, str] = {
    Protocol.XRAY: "VLESS (TCP)", Protocol.HYSTERIA2: "Hysteria2", Protocol.XHTTP: "VLESS (HTTP)",
}


def seeded_templates(available: Availability) -> list[BundleTemplate]:
    """The two seeded templates as the code knows them (no id): the choice of a bot without
    a template store."""
    return [BundleTemplate(id=0, name=kind.value, slug=kind.value, kind=kind.value, members=FACTORY_MEMBERS[kind.value])
            for kind in bundle_kinds(available)]


def members_now(
    template: BundleTemplate, available: Availability, relays: RelaySnapshot = EMPTY_RELAYS
) -> tuple[BundleMember, ...]:
    """The keys a subscription made from *template* now would get: a member through a relay
    counts only while that relay is enabled and «в подписках»."""
    if not available.subscription_enabled:
        return ()
    slots = template_composition(template, [relay.name for relay in relays.for_subscriptions], relays.locations)
    return tuple(member for member in slots if member_protocol(member) in available.protocols)


def offered_now(
    templates: Iterable[BundleTemplate], available: Availability, relays: RelaySnapshot = EMPTY_RELAYS
) -> list[BundleTemplate]:
    """The *templates* that would hold a key now, in the order of their buttons: the default
    first, then by age — while there are only the two seeded ones as they came, by age alone.
    The untouched «Расширенная» is left out while it would hold exactly what the untouched
    «Базовая» next to it holds (XHTTP off)."""
    held = [tpl for tpl in templates if members_now(tpl, available, relays)]
    kinds = {kind.value for kind in bundle_kinds(available)}
    both = {"basic", "extended"} <= {tpl.factory for tpl in held}
    shown = [tpl for tpl in held if not (both and tpl.factory == "extended" and "extended" not in kinds)]
    seeded = all(tpl.factory for tpl in shown)
    return sorted(shown, key=lambda tpl: (not seeded and not tpl.is_default, tpl.id))


# ── one template ─────────────────────────────────────────────────────────────


def protocols_text(template: BundleTemplate, available: Availability, relays: RelaySnapshot = EMPTY_RELAYS) -> str:
    """``{protocols}``: the template's protocols switched on now, each once, in its order."""
    found = dict.fromkeys(member_protocol(member) for member in members_now(template, available, relays))
    return ", ".join(_PROTOCOL_LABELS[protocol] for protocol in found)


def automatic_description(
    template: BundleTemplate, available: Availability, relays: RelaySnapshot = EMPTY_RELAYS
) -> str:
    """The description of a template without one of the admin's (plain text)."""
    if template.factory is not None:
        return bundle_kind_description(KeyBundleKind(template.factory), available)
    return ", ".join(dict.fromkeys(
        create_type_label(member.key_type.value, member.transport, member.xhttp_profile)
        for member in members_now(template, available, relays)
    ))


def description_html(template: BundleTemplate, available: Availability, relays: RelaySnapshot = EMPTY_RELAYS) -> str:
    own = own_description(template)
    if own:
        return to_html(own, protocols=protocols_text(template, available, relays))
    return h(automatic_description(template, available, relays) or t("none"))


@dataclass(frozen=True, slots=True)
class RelayWays:
    """Through which relays (their labels) a subscription serves keys, and whether *every* key
    has a copy through each of them."""

    relays: tuple[str, ...] = ()
    every: bool = False


def relay_ways(
    template: BundleTemplate, available: Availability, relays: RelaySnapshot, *, main_basic_visible: bool = True
) -> RelayWays:
    """What the subscription SERVES, as services/key_bundles.served_children decides it: a basic
    one leaves out a server hidden «в базовых», unless nothing would be left."""
    held: dict[str | None, set[str]] = {}
    for member in members_now(template, available, relays):
        held.setdefault(member.relay, set()).add(member_name(member))
    if template.kind == "basic":
        held = {relay: names for relay, names in held.items()
                if basic_visible_child(relays, relay, main_visible=main_basic_visible)} or held
    through = [relay for relay in relays.for_subscriptions if relay.name in held]
    direct = held.get(None, set())
    return RelayWays(tuple(relay.label for relay in through),
                     bool(direct) and all(held[relay.name] >= direct for relay in through))


# ── the screen ───────────────────────────────────────────────────────────────


def choice_text(
    templates: Sequence[BundleTemplate], available: Availability, relays: RelaySnapshot = EMPTY_RELAYS,
    *, main_basic_visible: bool = True,
) -> str:
    """The whole screen, always short enough for one message: a relay or a template added after
    the descriptions were saved costs the descriptions, never the screen."""
    text = _screen(templates, available, relays, main_basic_visible)
    if message_length(text) <= TELEGRAM_TEXT_LIMIT:
        return text
    return "\n\n".join([t("bundle_kind_prompt"), "\n".join(f"<b>{h(template_title(tpl))}</b>" for tpl in templates)])


def _screen(
    templates: Sequence[BundleTemplate], available: Availability, relays: RelaySnapshot, main_basic_visible: bool
) -> str:
    ways = [relay_ways(tpl, available, relays, main_basic_visible=main_basic_visible) for tpl in templates]
    same = len(set(ways)) == 1
    blocks = [t("bundle_kind_prompt")]
    for tpl, way in zip(templates, ways, strict=True):
        lines = [f"<b>{h(template_title(tpl))}</b>", description_html(tpl, available, relays)]
        if way.relays and not same:
            lines.append(t("bundle_tpl_relays_every" if way.every else "bundle_tpl_relays_some",
                           relays=h(", ".join(way.relays))))
        blocks.append("\n".join(lines))
    if same and ways[0].relays:
        blocks.append(t("bundle_kind_relay_note" if ways[0].every else "bundle_kind_relay_note_some",
                        relays=h(", ".join(ways[0].relays))))
    return "\n\n".join(blocks)


def choice_length(
    templates: Sequence[BundleTemplate], available: Availability, relays: RelaySnapshot = EMPTY_RELAYS,
    *, main_basic_visible: bool = True,
) -> int:
    """How long the full screen is in the longest language (for the check of a save)."""
    longest = 0
    for language in LANGUAGES if templates else ():
        with use_locale(language):
            longest = max(longest, message_length(_screen(templates, available, relays, main_basic_visible)))
    return longest


async def screen_context(services: Services) -> tuple[Availability, RelaySnapshot, bool]:
    """What the screen is counted from: the protocols on now, the relays, main «в базовых»."""
    catalog = getattr(services, "relays", None)
    main_in_basic = getattr(catalog, "main_in_basic", None)
    return (
        await current_availability(services),
        catalog.snapshot if catalog is not None else EMPTY_RELAYS,
        await main_in_basic() if main_in_basic is not None else True,
    )


async def longest_screen(services: Services, templates: Sequence[BundleTemplate]) -> int:
    """services/key_templates_admin.KeyTemplateService.choice_length: the screen of a user who
    sees every template."""
    available, relays, main = await screen_context(services)
    return choice_length(offered_now(templates, available, relays), available, relays, main_basic_visible=main)


def message_length(text: str) -> int:
    """How much of one message *text* (HTML) takes: Telegram counts UTF-16 units without the
    tags, the bot's own cap (bot/messages.cap_telegram_html) the characters with them."""
    return max(len(text), len(html.unescape(_TAG_RE.sub("", text)).encode("utf-16-le")) // 2)
