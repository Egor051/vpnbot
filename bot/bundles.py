"""UI layer for all-in-one subscription bundles: the flag gate, the sub-URL and the
text of the screens a bundle has to itself — its detail view, config, stats and the
create wizard's confirmation.

What is NOT here: the bundle's list card, title and status word. Those live in
``bot/formatters.py`` next to their key equivalents, because «My keys» renders keys
and bundles interleaved in one list — they are the same card for two entities, and
keeping them in separate modules is how they drift apart. This module imports them
back for the screens above.

Everything below is inert while ``SUBSCRIPTION_ENABLED`` is false: the create menu
does not offer the option, the key list contains no bundles, and
:func:`require_subscription_ui` refuses a hand-crafted ``bundle:*`` callback
before any service is touched.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING
from urllib.parse import quote

from bot.availability import Availability
from bot.container import Services
from bot.formatters import (
    bundle_card_text,
    bundle_note_for_viewer,
    bundle_status_text,
    bundle_title,
    create_type_label,
    sum_traffic_figures,
    traffic_figures_inline,
    traffic_stale_mark,
)
from bot.protocol_texts import bundle_awg_notice, bundle_kind_description, bundle_kinds
from config.settings import Settings
from i18n import t
from models.dto import KeyBundle, KeyTrafficStatsView, VpnKey
from models.enums import KeyBundleKind, VpnKeyType
from services.errors import InvalidOperation
from services.key_bundles import (
    BundleMember,
    KeyBundleCreateResult,
    member_protocol,
    served_children,
    template_composition,
)
from services.key_templates import BundleTemplate
from services.relay import EMPTY_RELAYS, RelaySnapshot
from utils.display_time import DATETIME_S, when
from utils.formatting import code, format_bytes, format_expiry_date, h

if TYPE_CHECKING:
    from services.key_templates_admin import KeyTemplateService

logger = logging.getLogger(__name__)

# The pseudo key-type the create wizard carries in its FSM data for an all-in-one
# bundle. Deliberately NOT a VpnKeyType member: a bundle is a parent row, not a
# protocol, and no key of this type is ever written.
BUNDLE_KEY_TYPE = "bundle"

# HTTPS default port — omitted from the sub-URL so a standard deployment yields
# the short, copy-pasteable form.
_DEFAULT_HTTPS_PORT = 443


# ── flag gate ─────────────────────────────────────────────────────────────────


def subscription_ui_enabled(services: Services) -> bool:
    """Whether the all-in-one UI may be shown at all."""
    return bool(services.settings.subscription_enabled)


def require_subscription_ui(services: Services) -> None:
    """Refuse a bundle interaction while ``SUBSCRIPTION_ENABLED`` is false.

    Hiding the buttons is not enough: callback data is client-supplied, so a
    replayed or hand-typed ``bundle:*`` payload would otherwise reach the service
    layer. Raising here keeps the flag's promise that with it off the bot behaves
    exactly as it did before this feature existed.
    """
    if not services.settings.subscription_enabled:
        raise InvalidOperation("All-in-one подписка сейчас отключена", key="err_subscription_disabled")


# ── subscription URL ──────────────────────────────────────────────────────────


def subscription_host(settings: Settings) -> str:
    """The public hostname the subscription endpoint is reachable at.

    Not a setting of its own and not a constant: the endpoint terminates TLS with
    a copy of the very certificate Hysteria2 already uses (see
    ``docs/subscription.md``), so the host clients must address is that
    certificate's domain — ``HYSTERIA2_SNI``, falling back to ``HYSTERIA2_HOST``
    when only the latter is set. Deriving it keeps the URL, the certificate and
    the hy2 links on one domain by construction instead of by an operator
    remembering to keep two values in sync.
    """
    return (settings.hysteria2_sni or settings.hysteria2_host).strip()


def subscription_backup_host(services: Services) -> str | None:
    """The host of the subscription's second URL, through an internal relay (services/relay_failover.py)."""
    failover = getattr(services, "relay_failover", None)
    return failover.backup_host if failover is not None else None


def subscription_url(settings: Settings, token: str, *, host: str | None = None) -> str | None:
    """Build ``https://<host>[:<port>]/sub/<token>``, or None when unreachable.

    *host*: another name of the same endpoint — the backup URL's (docs/relay-roles.md).

    Returns None — never a half-built URL — when the endpoint has no public
    listener (``SUBSCRIPTION_PUBLIC_PORT=0``, i.e. loopback-only) or no host is
    configured, so the config screen can say so plainly instead of handing the
    user a link that cannot resolve.
    """
    host = host or subscription_host(settings)
    port = settings.subscription_public_port
    if not host or port <= 0:
        return None
    # A bare IPv6 literal has to be bracketed before a port can be appended.
    netloc = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if port != _DEFAULT_HTTPS_PORT:
        netloc = f"{netloc}:{port}"
    return f"https://{netloc}/sub/{quote(token, safe='')}"


# ── labels ────────────────────────────────────────────────────────────────────


def bundle_member_label(member: BundleMember) -> str:
    """Human label for one member of the composition seam."""
    return create_type_label(
        member.key_type.value, member.transport, member.xhttp_profile, relay=member.relay
    )


def bundle_key_label(key: VpnKey) -> str:
    """Human label for one provisioned child key."""
    return create_type_label(key.key_type.value, key.transport, key.xhttp_profile, relay=key.relay)


def bundle_kind_label(kind: KeyBundleKind) -> str:
    """«Базовая» / «Расширенная» — the name of a bundle kind."""
    return t(f"bundle_kind_{kind.value}")


def bundle_kind_prompt(
    available: Availability,
    *,
    relay_labels: Sequence[str] = (),
    relays: RelaySnapshot = EMPTY_RELAYS,
    kinds: Sequence[KeyBundleKind] | None = None,
    templates: Sequence[BundleTemplate] = (),
) -> str:
    """The kind-choice screen of the create wizard: every offered kind, explained.

    Each description is built from the composition filtered by *available*
    (:func:`bot.protocol_texts.bundle_kind_description`), so a switched-off
    protocol is never promised; the kinds themselves come from
    :func:`bot.protocol_texts.bundle_kinds` and match :func:`bundle_kind_keyboard`'s
    buttons.

    *relay_labels* are the relays new bundles get members through (enabled and
    «в подписках», in relay order); each kind then also carries a copy of its
    members through each of them, which is said once below the descriptions.

    *kinds* narrows the built-in kinds to those the user may pick (a built-in an
    admin keeps to admins is not described); *templates* are the admin's own
    templates offered to this user (docs/key-templates.md), described after the
    built-ins by their description or, without one, by what they hold now through
    *relays*.
    """
    shown = bundle_kinds(available) if kinds is None else tuple(k for k in bundle_kinds(available) if k in kinds)
    blocks = "\n\n".join(
        [
            f"<b>{t(f'bundle_kind_{kind.value}')}</b>\n{bundle_kind_description(kind, available)}"
            for kind in shown
        ]
        + [f"<b>{h(template.name)}</b>\n{bundle_template_description(template, available, relays)}" for template in templates]
    )
    text = f"{t('bundle_kind_prompt')}\n\n{blocks}"
    if relay_labels:
        text += f"\n\n{t('bundle_kind_relay_note', relays=h(', '.join(relay_labels)))}"
    return text


async def bundle_template_name(services: Services, bundle: KeyBundle) -> str | None:
    """The name of the admin's own template *bundle* was built from; None for a built-in.

    Best effort: a card is never refused for it — a lookup error shows the kind.
    """
    templates: KeyTemplateService | None = getattr(services, "key_templates", None)
    if templates is None or bundle.template_id is None:
        return None
    try:
        template = await templates.repo.get(bundle.template_id)
    except Exception:
        logger.debug("bundle %s: template lookup failed", bundle.id, exc_info=True)
        return None
    return template.name if template is not None and not template.builtin else None


def template_available(
    template: BundleTemplate, available: Availability, relays: RelaySnapshot = EMPTY_RELAYS
) -> bool:
    """Whether *template* would hold at least one key now: its slots as a create expands
    them (*relays*: a member through a relay counts only while that relay is enabled and
    «в подписках»), then their protocols against the switches."""
    if not available.subscription_enabled:
        return False
    return any(member_protocol(member) in available.protocols for member in _slots(template, relays))


def _slots(template: BundleTemplate, relays: RelaySnapshot) -> tuple[BundleMember, ...]:
    return template_composition(template, [relay.name for relay in relays.for_subscriptions], relays.locations)


def bundle_template_description(
    template: BundleTemplate, available: Availability, relays: RelaySnapshot = EMPTY_RELAYS
) -> str:
    """An admin template on the choice screen: its description, else what it holds now."""
    if template.description:
        return h(template.description)
    labels: list[str] = []
    for member in _slots(template, relays):
        if member_protocol(member) not in available.protocols:
            continue
        label = create_type_label(member.key_type.value, member.transport, member.xhttp_profile)
        if label not in labels:
            labels.append(label)
    return h(", ".join(labels))


def bundle_has_vless(keys: list[VpnKey]) -> bool:
    """Whether a fingerprint can be applied to this bundle at all.

    The fingerprint is a VLESS/REALITY client setting; Hysteria2 has no such knob.
    A bundle provisioned while the Xray module was off therefore has nothing to
    apply one to, and its screen must not offer the row.
    """
    return any(key.key_type is VpnKeyType.XRAY for key in keys)


# ── cards ─────────────────────────────────────────────────────────────────────


def bundle_notices(available: Availability, *, with_marks_legend: bool = True) -> list[str]:
    """The notices every subscription screen ends with, in reading order.

    The preference-mark legend comes FIRST and is the louder of the two: it is what
    a user needs before touching the profiles the client just imported, whereas the
    AmneziaWG note explains an absence. ``with_marks_legend`` drops it on screens
    shown before the subscription exists, where there are no marked keys yet to
    rank, and for a basic subscription, whose names carry no circles at all (see
    :func:`marks_legend_for`).

    The AmneziaWG note exists only while AmneziaWG is offered at all — explaining
    the absence of a protocol the user cannot get anyway would be news about it.
    May therefore be empty; append it with :func:`_with_notices`.
    """
    notices: list[str] = []
    awg_notice = bundle_awg_notice(available)
    if awg_notice is not None:
        notices.append(awg_notice)
    if with_marks_legend:
        return [t("bundle_marks_legend"), *([""] if notices else []), *notices]
    return notices


def _with_notices(lines: list[str], notices: list[str]) -> list[str]:
    """Append *notices* after a blank line — or nothing at all when there are none."""
    if notices:
        lines.extend(["", *notices])
    return lines


def marks_legend_for(bundle: KeyBundle) -> bool:
    """Whether this bundle's screens explain the preference circles.

    Only an EXTENDED subscription names its members with circles; a basic one
    names them like standalone keys (with the server flag), so the legend would
    explain something the user never sees.
    """
    return bundle.kind is KeyBundleKind.EXTENDED


def bundle_detail_text(
    bundle: KeyBundle,
    keys: list[VpnKey],
    *,
    viewer_user_id: int,
    available: Availability,
    views: list[KeyTrafficStatsView] | None = None,
    relays: RelaySnapshot = EMPTY_RELAYS,
    main_basic_visible: bool = True,
    template_name: str | None = None,
) -> str:
    """The full bundle screen: card, what is inside it, its traffic, its notices.

    *template_name* is the admin's own template the subscription was built from
    (:func:`bundle_template_name`); it replaces the kind in the kind row.

    «Состав» is what the subscription SERVES — :func:`_composition_block`, with
    *relays* (the relays table) and *main_basic_visible* (the main server's «👁 в
    базовых») exactly as the endpoint reads them; a BASIC subscription does not list
    the keys of a hidden server. The traffic block counts every child: it is what
    was really used.

    ``views`` carries the children's traffic, rendered here rather than behind a
    «Статистика» button — the same move the per-key screen makes. ``None`` means the
    figures could not be sampled at all, and the block says so instead of showing
    zeroes.
    """
    note = bundle_note_for_viewer(bundle, viewer_user_id)
    lines = [
        f"<b>{h(bundle_title(bundle))}</b>",
        f"{t('field_status')}: {h(bundle_status_text(bundle.status))}",
        f"{t('field_bundle_kind')}: {h(template_name or bundle_kind_label(bundle.kind))}",
        f"{t('field_label')}: {code(bundle.label)}",
        f"{t('field_created')}: {h(when(bundle.created_at, DATETIME_S))}",
        f"{t('field_updated')}: {h(when(bundle.updated_at, DATETIME_S))}",
    ]
    expires_at = next((key.expires_at for key in keys if key.expires_at), None)
    if expires_at:
        lines.append(f"{t('field_expires')}: {h(format_expiry_date(expires_at))}")
    lines.append(f"{t('field_note')}: {h(note or t('none'))}")
    lines.append("")
    lines.append(_composition_block(bundle, keys, relays, main_basic_visible=main_basic_visible))
    lines.append("")
    lines.extend(bundle_stats_block(views))
    _with_notices(lines, bundle_notices(available, with_marks_legend=marks_legend_for(bundle)))
    return "\n".join(lines)


def _composition_block(
    bundle: KeyBundle, keys: Sequence[VpnKey], relays: RelaySnapshot, *, main_basic_visible: bool
) -> str:
    """«Состав»: the preview of the profile list the client imports — the children
    the subscription serves, in the order it serves them.

    Decided by :func:`services.key_bundles.served_children`, the very function the
    subscription endpoint renders with: no second filter here that could drift from
    it. A child the subscription does not serve (its server hidden «в базовых» in a
    basic subscription, its relay switched off, not active) is not listed; when
    nothing is served the block says so instead of standing empty.
    """
    if not keys:
        return f"{t('bundle_composition')}: {h(t('none'))}"
    served = served_children(bundle.kind, keys, relays, main_basic_visible=main_basic_visible).keys
    if not served:
        return f"{t('bundle_composition')}: {t('bundle_composition_nothing_served')}"
    entries = "\n".join(f"• {h(bundle_key_label(key))} #{key.id}" for key in served)
    return f"{t('bundle_composition')}:\n{entries}"


# ── create ────────────────────────────────────────────────────────────────────


def bundle_create_confirm_text(
    note: str | None,
    *,
    expires_at: str | None,
    available: Availability,
    fingerprint: str | None = None,
    kind: KeyBundleKind = KeyBundleKind.EXTENDED,
    template_name: str | None = None,
) -> str:
    """Confirmation screen of the create wizard for an all-in-one bundle.

    ``fingerprint`` is absent only when the bundle will carry no VLESS child at all
    (the Xray module is off), so the line is omitted rather than showing a value
    that nothing would apply.
    """
    lines = [
        t("bundle_create_confirm_title"),
        f"{t('field_type')}: {h(t('bundle_type_label'))}",
        f"{t('field_bundle_kind')}: {h(template_name or bundle_kind_label(kind))}",
        f"{t('field_note')}: {h(note or t('none'))}",
    ]
    if fingerprint:
        lines.append(f"Fingerprint: {h(fingerprint)}")
    lines.append(f"{t('field_expires_at')}: {h(format_expiry_date(expires_at))}")
    # No mark legend here: nothing has been provisioned yet, so there are no
    # marked keys on screen for it to explain.
    _with_notices(lines, bundle_notices(available, with_marks_legend=False))
    return "\n".join(lines)


def bundle_created_text(
    result: KeyBundleCreateResult,
    *,
    viewer_user_id: int,
    settings: Settings,
    available: Availability,
    relays: RelaySnapshot = EMPTY_RELAYS,
    main_basic_visible: bool = True,
    backup_host: str | None = None,
) -> str:
    """What the user gets after a successful create — including a partial one.

    A bundle may legitimately come out smaller than the full composition, so the
    actual contents are always spelled out and the omissions named — but only
    omissions of a protocol the user can still see (a member left out because its
    relay is down). A member skipped because its protocol is switched off is not
    named: the kind description never promised it, and naming it would tell the
    user about a protocol they cannot get.

    Ends with the subscription URL itself, exactly as the single-key flow ends with
    the key's ``vless://``/``hy2://`` link: the deliverable of the wizard belongs on
    screen when the wizard finishes, not one tap away behind «Конфиг». The token
    reaches the chat message and nothing else — no log line and no audit field
    formats it, the same contract the config screen keeps.
    """
    lines = [
        t("bundle_created_title"),
        "",
        bundle_card_text(result.bundle, viewer_user_id=viewer_user_id),
        "",
        _composition_block(result.bundle, list(result.keys), relays, main_basic_visible=main_basic_visible),
    ]
    visible_skipped = [member for member in result.skipped if member_protocol(member) in available]
    if visible_skipped:
        skipped = ", ".join(bundle_member_label(member) for member in visible_skipped)
        lines.append("")
        lines.append(t("bundle_created_skipped", skipped=h(skipped)))
    lines.append("")
    lines.extend(_subscription_block(result.bundle, settings, backup_host))
    _with_notices(lines, bundle_notices(available, with_marks_legend=marks_legend_for(result.bundle)))
    return "\n".join(lines)


# ── config ────────────────────────────────────────────────────────────────────


def _subscription_block(bundle: KeyBundle, settings: Settings, backup_host: str | None = None) -> list[str]:
    """The sub-URL with its two footnotes, or the "not published yet" notice.

    Shared by the config screen and the just-created screen so the credential is
    presented identically on both — including the warning that the link *is* the
    credential. The URL is emitted as a ``<code>`` block, which Telegram makes
    tap-to-copy. The QR of the same URL is not part of this text: the config
    handler sends it as a separate image.
    """
    url = subscription_url(settings, bundle.token)
    if url is None:
        return [t("bundle_config_unavailable")]
    backup = subscription_url(settings, bundle.token, host=backup_host) if backup_host else None
    second = [t("bundle_config_backup"), code(backup), ""] if backup is not None and backup != url else []
    return [code(url), "", *second, t("bundle_config_hint"), t("bundle_config_secret_warning")]


def bundle_config_text(
    bundle: KeyBundle, settings: Settings, available: Availability, *, backup_host: str | None = None,
) -> str:
    """The sub-URL screen (and the second URL, through an internal relay, when there is one)."""
    lines = [f"<b>{h(bundle_title(bundle))}</b>", "", *_subscription_block(bundle, settings, backup_host)]
    _with_notices(lines, bundle_notices(available, with_marks_legend=marks_legend_for(bundle)))
    return "\n".join(lines)


# ── stats ─────────────────────────────────────────────────────────────────────

# Protocol buckets for the breakdown. The four Xray children (TCP + three XHTTP
# profiles) collapse into one VLESS row: the user cares which protocol burned the
# traffic, and their per-key numbers are still one tap away on each child key.
_STATS_BUCKETS: tuple[tuple[VpnKeyType, str], ...] = (
    (VpnKeyType.XRAY, "VLESS"),
    (VpnKeyType.HYSTERIA2, "Hysteria2"),
)


def bundle_stats_block(views: list[KeyTrafficStatsView] | None) -> list[str]:
    """Bundle totals WITH a per-protocol split, as lines of the bundle screen.

    The split is not decoration: the two numbers come from different sources
    (Xray's stats API vs. the Hysteria2 trafficStats endpoint) and one of them can
    be unavailable while the other is fine. A single summed figure would hide both
    that gap and which protocol a traffic spike came from.

    Every figure — the per-protocol rows and the total alike — goes through
    :func:`bot.formatters.sum_traffic_figures`, the one place that decides what a
    traffic number means. This screen used to decide for itself: it dropped any
    key whose latest poll had not confirmed its counters and summed a 0 into the
    total, so a subscription showed «недоступно» and 0 B while the very keys
    listed under it showed their real figures.
    """
    lines = [t("stats_block_title")]
    if not views:
        lines.append(t("bundle_stats_empty") if views is not None else t("stats_not_available_yet"))
        return lines

    breakdown: list[str] = []
    for key_type, label in _STATS_BUCKETS:
        bucket = [view for view in views if view.key.key_type == key_type]
        if not bucket:
            continue
        figures = sum_traffic_figures(view.stats for view in bucket)
        if not figures.known:
            breakdown.append(f"• {h(label)}: {h(t('bundle_stats_unavailable'))}")
            continue
        breakdown.append(f"• {h(label)}: {h(traffic_figures_inline(figures))}")

    total = sum_traffic_figures(view.stats for view in views)
    lines.extend(
        [
            t("bundle_stats_total"),
            f"{t('field_downloaded')}: {h(format_bytes(total.downloaded_bytes))}",
            f"{t('field_uploaded')}: {h(format_bytes(total.uploaded_bytes))}",
            *([h(traffic_stale_mark(total))] if total.stale else []),
            "",
            t("bundle_stats_by_protocol"),
            *breakdown,
        ]
    )
    return lines


# ── note ──────────────────────────────────────────────────────────────────────


def bundle_note_confirm_text(bundle: KeyBundle, note: str | None) -> str:
    """Confirmation of a note change, mirroring ``note_confirm_text`` for keys."""
    return (
        f"{t('note_confirm_title')}\n"
        f"{t('note_confirm_key')}: {h(bundle_title(bundle))}\n"
        f"{t('note_confirm_new_note')}: {h(note or t('none'))}"
    )
