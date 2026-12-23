
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from datetime import datetime, timezone
import ipaddress
from urllib.parse import quote
from html import escape

from aiogram.types import User as TgUser

from config.settings import Settings
from i18n import t
from models.dto import (
    AccessRequest,
    KeyBundle,
    KeyTrafficStatsView,
    OwnerTrafficSummary,
    ProxyAccessStatsItem,
    ProxyAdminStats,
    ProxyAccess,
    ProxyLifecycleStats,
    ProxyUserStats,
    TrafficStats,
    UnblockUserWarning,
    User,
    VpnKey,
)
from repositories.dashboard import TRAFFIC_WINDOW_DAYS
from repositories.protocol_modules import PROTOCOL_DISPLAY, ProtocolModule
from models.enums import (
    KeyBundleStatus,
    ProxyAccessStatus,
    ProxyAccessType,
    UserRole,
    VpnKeyStatus,
    VpnKeyType,
)
from repositories.announcements import AnnouncementBatch
from services.backend_health import BackendHealthStatus
from services.dashboard import DashboardSnapshot
from services.health import HealthCheckResult
from services.key_naming import NameStyle, key_display_name
from services.online_clients import OnlineClients
from services.relay import RelaySnapshot, RelayUnavailable, relay_link_host
from services.protocol_availability import Protocol
from services.server_status import ServerStatus
from services.service_text import say, say_code
from services.traffic_stats import reason_said

if TYPE_CHECKING:
    # Type-only: services/{xray,awg,hysteria}.py import this module, and
    # bot.availability / bot.protocol_texts reach those services through
    # services.key_bundles — a runtime import here would close that cycle.
    from bot.availability import Availability
from utils.formatting import (
    code,
    format_bytes,
    format_expiry_date,
    format_greeting_name,
    format_msk_datetime,
    format_msk_time,
    format_user_display,
    h,
)
from utils.redact import redact as _redact


def short_note(note: str | None, limit: int = 42) -> str:
    if not note:
        return t("none")
    value = note.strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def role_text(role: UserRole) -> str:
    return {
        UserRole.SUPERADMIN: t("role_superadmin"),
        UserRole.APPROVED_USER: t("role_approved"),
        UserRole.PENDING_USER: t("role_pending"),
        UserRole.BLOCKED_USER: t("role_blocked"),
    }.get(role, role.value)


def status_text(status: VpnKeyStatus) -> str:
    return {
        VpnKeyStatus.PENDING_APPLY: t("key_status_pending_apply"),
        VpnKeyStatus.ACTIVE: t("key_status_active"),
        VpnKeyStatus.APPLY_FAILED: t("key_status_apply_failed"),
        VpnKeyStatus.PENDING_REVOKE: t("key_status_pending_revoke"),
        VpnKeyStatus.REVOKED: t("key_status_revoked"),
        VpnKeyStatus.PENDING_DELETE: t("key_status_pending_delete"),
        VpnKeyStatus.DELETE_FAILED: t("key_status_delete_failed"),
        VpnKeyStatus.DELETED: t("key_status_deleted"),
        VpnKeyStatus.FAILED: t("key_status_failed"),
    }.get(status, status.value)


def key_type_label(key: VpnKey) -> str:
    """Human label for a key by protocol + transport.

    "VLESS (TCP)" / "VLESS (HTTP)" for Xray keys, "AmneziaWG" for AWG keys.
    Legacy Xray keys (no/unknown transport) read as "VLESS (TCP)".
    """
    if key.key_type == VpnKeyType.AWG:
        return "AmneziaWG"
    if key.key_type == VpnKeyType.HYSTERIA2:
        return relay_label("Hysteria2", key.relay)
    transport = str(getattr(key, "transport", "tcp") or "tcp").lower()
    return relay_label("VLESS (HTTP)" if transport == "http" else "VLESS (TCP)", key.relay)


def relay_label(label: str, relay: str | None) -> str:
    """Append the relay marker to a protocol label for a key issued via a relay.

    A direct key (``relay is None``) keeps its label byte-for-byte, so every
    screen that showed it before reads exactly the same.
    """
    if not relay:
        return label
    return f"{label} · {t('relay_marker')}"


def relay_unavailable_config_text(title: str, exc: RelayUnavailable) -> str:
    """The config text of a key whose relay cannot render a link right now.

    Used right after a key was created when its relay was switched off in the
    admin panel in between: the key is live, so creation must still succeed and
    hand the key back (a bundle has to own it, or roll it back) — the screen just
    says why there is no link instead of showing one.
    """
    return f"<b>{h(title)}</b>\n\n{h(t(exc.key or 'err_relay_unavailable', **(exc.params or {})))}"


def key_title(key: VpnKey) -> str:
    return f"{key_type_label(key)} #{key.id}"


def key_config_card(title: str, key: VpnKey, link: str, *, label: str | None, note: str | None) -> str:
    """The config screen of one key: title, status, label and note, then its link.

    One layout for every protocol, with its field names in the viewer's language.
    """
    label_line = f"\n{t('field_label')}: {h(label)}" if label else ""
    note_line = f"\n{t('field_note')}: {h(note)}" if note else ""
    return f"<b>{title}</b>\n{t('field_status')}: {status_text(key.status)}{label_line}{note_line}\n\n{code(link)}"


def key_note_for_viewer(key: VpnKey, viewer_user_id: int) -> str | None:
    if not key.note:
        return None
    note_owner_id = getattr(key, "note_owner_id", None) or key.owner_user_id
    return key.note if int(note_owner_id) == int(viewer_user_id) else None


def key_display_label(key: VpnKey, viewer_user_id: int | None = None) -> str:
    if key.email_label:
        return key.email_label
    note = key_note_for_viewer(key, viewer_user_id) if viewer_user_id is not None else None
    if note:
        return note
    if key.public_key:
        return key.public_key[:12] + "..."
    return key_title(key)


def main_menu_text(user: TgUser) -> str:
    name = format_greeting_name(user.id, user.first_name, user.username)
    return t("main_menu_text", name=name, rules=t("usage_rules"), warning=t("server_restart_warning"))


def settings_intro_text() -> str:
    """Build the settings panel text: explanations of each button shown above them."""
    return f"{t('settings_title')}\n\n{t('settings_intro')}"


def owner_traffic_lines(traffic: OwnerTrafficSummary) -> list[str]:
    """An owner's traffic as BOTH scopes, each split into ↓ / ↑ / sum.

    One number could not be right for both readers. The personal cabinet counted
    only downloads over the keys a user still has; the dashboard counted ↓ + ↑
    over every key plus the deleted-key archive. Both were correct answers to
    different questions, and neither said which question it answered — so the
    same account read as two different figures depending on the screen. The fix
    is to print both, each labelled, from one query
    (:mod:`repositories.traffic_scope`).
    """
    return [
        t("traffic_scopes_title"),
        t(
            "traffic_scope_current",
            down=format_bytes(traffic.current_keys.downloaded_bytes),
            up=format_bytes(traffic.current_keys.uploaded_bytes),
            total=format_bytes(traffic.current_keys.total_bytes),
        ),
        t(
            "traffic_scope_all_time",
            down=format_bytes(traffic.all_time.downloaded_bytes),
            up=format_bytes(traffic.all_time.uploaded_bytes),
            total=format_bytes(traffic.all_time.total_bytes),
        ),
    ]


def personal_cabinet_text(
    user: User,
    *,
    active_xray: int,
    active_awg: int,
    active_hysteria2: int,
    traffic: OwnerTrafficSummary,
    proxy_count: int,
    available: "Availability",
) -> str:
    """Build the personal cabinet card: profile fields plus a personal summary.

    The per-protocol breakdown of active keys names only the protocols that are
    available (or that the user still holds a key of) — see
    :func:`bot.protocol_texts.cabinet_active_keys_line`.
    """
    from bot.protocol_texts import cabinet_active_keys_line  # local import: see TYPE_CHECKING above

    username = f"@{user.username}" if user.username else t("not_specified")
    lines = [
        t("cabinet_title"),
        f"{t('field_tg_id')}: {code(user.telegram_user_id)}",
        f"{t('field_name')}: {h(user.first_name or t('not_specified'))}",
        f"{t('field_username')}: {h(username)}",
        f"{t('field_role')}: {h(role_text(user.role))}",
        f"{t('field_registered')}: {h(format_msk_datetime(user.created_at))}",
        "",
        cabinet_active_keys_line(
            {Protocol.XRAY: active_xray, Protocol.AWG: active_awg, Protocol.HYSTERIA2: active_hysteria2},
            available,
        ),
        *owner_traffic_lines(traffic),
        t("cabinet_proxy_count", count=proxy_count),
    ]
    return "\n".join(lines)


def key_list_card(key: VpnKey, *, viewer_user_id: int) -> str:
    note = key_note_for_viewer(key, viewer_user_id)
    label = key_display_label(key, viewer_user_id=viewer_user_id)
    parts = [
        # Status rides the heading behind a dot, exactly as the entry's button
        # below spells it — the card and the button then read as one line each
        # instead of the card spending a whole row on a word the button repeats.
        f"<b>{key_title(key)} · {h(status_text(key.status))}</b>",
        f"{t('field_label')}: {code(label)}",
        f"{t('field_created')}: {h(format_msk_datetime(key.created_at))}",
    ]
    if key.expires_at:
        parts.append(f"{t('field_expires')}: {h(format_expiry_date(key.expires_at))}")
    if not note or label != note:
        parts.append(f"{t('field_note')}: {h(short_note(note))}")
    if key.client_ip and key.key_type != VpnKeyType.AWG:
        parts.append(f"{t('field_ip')}: {code(key.client_ip)}")
    return "\n".join(parts)


def bundle_status_text(status: KeyBundleStatus) -> str:
    """Localized bundle status.

    ``KeyBundleStatus`` shares its vocabulary with ``VpnKeyStatus`` on purpose, so
    the existing ``key_status_*`` strings are reused rather than duplicated — a
    bundle and its children always read the same word for the same state.
    """
    return {
        KeyBundleStatus.ACTIVE: t("key_status_active"),
        KeyBundleStatus.PENDING_REVOKE: t("key_status_pending_revoke"),
        KeyBundleStatus.REVOKED: t("key_status_revoked"),
        KeyBundleStatus.PENDING_DELETE: t("key_status_pending_delete"),
        KeyBundleStatus.DELETE_FAILED: t("key_status_delete_failed"),
        KeyBundleStatus.DELETED: t("key_status_deleted"),
    }.get(status, status.value)


def bundle_title(bundle: KeyBundle) -> str:
    """``All-in-One #177`` — the bundle's heading on every screen.

    Numbered from ``display_no``, which is reserved out of the vpn_keys id space, so
    a subscription continues the same running count as the user's ordinary keys
    instead of restarting at «#1». The bundle is still *addressed* by ``id``
    everywhere in callback data.
    """
    return t("bundle_title", id=bundle.display_no)


def bundle_note_for_viewer(bundle: KeyBundle, viewer_user_id: int) -> str | None:
    """A bundle note belongs to its owner and is never shown to anyone else."""
    if not bundle.note:
        return None
    return bundle.note if bundle.user_id == viewer_user_id else None


def bundle_card_text(bundle: KeyBundle, *, viewer_user_id: int) -> str:
    """The compact bundle card — the same four fields a key card shows.

    Lives next to :func:`key_list_card` because «My keys» renders the two
    interleaved in one date-sorted list: they are the same card for two entities,
    and keeping them apart is how they drift apart.
    """
    note = bundle_note_for_viewer(bundle, viewer_user_id)
    return "\n".join(
        [
            # Status behind a dot in the heading, like key_list_card and like the
            # entry's own button — the two entities keep reading identically.
            f"<b>{h(bundle_title(bundle))} · {h(bundle_status_text(bundle.status))}</b>",
            f"{t('field_label')}: {code(bundle.label)}",
            f"{t('field_created')}: {h(format_msk_datetime(bundle.created_at))}",
            f"{t('field_note')}: {h(short_note(note))}",
        ]
    )


def list_item_card(item: VpnKey | KeyBundle, *, viewer_user_id: int) -> str:
    """Render one entry of «My keys», whichever kind of entry it is."""
    if isinstance(item, KeyBundle):
        return bundle_card_text(item, viewer_user_id=viewer_user_id)
    return key_list_card(item, viewer_user_id=viewer_user_id)


def keys_page_text(
    items: list[VpnKey | KeyBundle],
    page: int,
    *,
    viewer_user_id: int,
    owner_user_id: int | None = None,
) -> str:
    """Render one page of «My keys» as a flat list of cards.

    Deliberately NOT grouped by protocol any more. The grouping only ever existed
    in the text — the keyboard below it listed the same entries in fetch order — so
    on any page that mixed protocols the cards and the buttons disagreed about
    which entry was which. One list in one order (newest first, see
    ``load_list_page``) removes the mismatch by construction, and all-in-one
    subscriptions take their place in it by date like everything else.
    """
    title = t("keys_user_title") if owner_user_id else t("keys_my_title")
    if not items:
        return f"{title}\n\n{t('one_key_one_device')}\n\n{t('keys_page_empty')}"
    cards = [list_item_card(item, viewer_user_id=viewer_user_id) for item in items]
    return "\n\n".join([t("keys_page_title", title=title, page=page + 1), t("one_key_one_device"), *cards])


def key_screen_text(key: VpnKey, *, viewer_user_id: int, stats: TrafficStats | None) -> str:
    """The key's own screen: its fields, then its traffic.

    The traffic is printed here instead of behind a «Статистика» button — a key's
    counters are something you look at *while* looking at the key. Separate from
    :func:`key_detail_text` because that card is also quoted where traffic makes no
    sense (the trial-key offer in ``/start``), and a stats heading with nothing
    under it would be worse there than no heading at all.
    """
    return "\n".join(
        [
            key_detail_text(key, viewer_user_id=viewer_user_id),
            "",
            *traffic_stats_block(stats),
        ]
    )


def key_detail_text(key: VpnKey, *, viewer_user_id: int) -> str:
    """The key's fields, without its traffic — see :func:`key_screen_text`."""
    note = key_note_for_viewer(key, viewer_user_id)
    label = key_display_label(key, viewer_user_id=viewer_user_id)
    lines = [
        f"<b>{key_title(key)}</b>",
        f"{t('field_status')}: {h(status_text(key.status))}",
        f"{t('field_label')}: {code(label)}",
        f"{t('field_created')}: {h(format_msk_datetime(key.created_at))}",
        f"{t('field_updated')}: {h(format_msk_datetime(key.updated_at))}",
    ]
    if key.expires_at:
        lines.append(f"{t('field_expires')}: {h(format_expiry_date(key.expires_at))}")
    if not note or label != note:
        lines.append(f"{t('field_note')}: {h(note or t('none'))}")
    if key.key_type == VpnKeyType.AWG:
        mtu = key.payload.get("mtu")
        if mtu is not None:
            # Printed as stored: a card is no place to fail on a malformed value
            # (the config read reports that one as corrupted).
            lines.append(f"MTU: {h(str(mtu).strip())}")
    else:
        fp = key.payload.get("fingerprint")
        if fp:
            lines.append(f"Fingerprint: {h(str(fp))}")
        if key.client_ip:
            lines.append(f"{t('field_ip')}: {code(key.client_ip)}")
        if key.public_key:
            lines.append(f"{t('field_pubkey')}: {code(key.public_key)}")
    return "\n".join(lines)


@dataclass(frozen=True)
class TrafficFigures:
    """What a screen may print about one key's — or one group of keys' — traffic.

    The single decision point behind every traffic figure the bot shows. Four
    screens used to read ``TrafficStats.available`` on their own and disagreed:
    the key card printed the last known counters and marked them stale, while the
    bundle card *hid* them and summed a 0 into the subscription total. So a
    subscription read «0 B» the moment one poll missed a counter, and the key
    inside it, one tap away, read the real figure.

    The rule, now in one place: the numbers ALWAYS come from the accumulated
    totals, which are never lost (``services/traffic_stats.py`` carries them
    across counter resets and missed polls). ``available`` decides exactly one
    thing — whether those numbers carry a "stale, last confirmed at ..." mark. A
    zero is printed only when the accumulated total really is zero.
    """

    downloaded_bytes: int
    uploaded_bytes: int
    # False only when nothing has ever been measured — no stats row at all, or a
    # row whose every poll so far has failed. Then there is no number to print
    # and the screen says so instead of printing a meaningless zero.
    known: bool
    # The latest poll did not confirm these figures (backend unreachable).
    stale: bool
    last_success_at: str | None
    unavailable_reason: str | None

    @property
    def total_bytes(self) -> int:
        return self.downloaded_bytes + self.uploaded_bytes


def traffic_figures(stats: TrafficStats | None) -> TrafficFigures:
    """Reduce a stored stats row to what the screens are allowed to print."""
    if stats is None:
        return TrafficFigures(
            downloaded_bytes=0,
            uploaded_bytes=0,
            known=False,
            stale=False,
            last_success_at=None,
            unavailable_reason=None,
        )
    # Never measured *and* currently unavailable: the totals are zero because
    # nothing was ever read, not because the key is idle. Say "no data" rather
    # than print a zero the backend never confirmed.
    known = stats.available or stats.last_success_at is not None
    return TrafficFigures(
        downloaded_bytes=stats.downloaded_bytes,
        uploaded_bytes=stats.uploaded_bytes,
        known=known,
        stale=not stats.available,
        last_success_at=stats.last_success_at,
        unavailable_reason=stats.unavailable_reason,
    )


def sum_traffic_figures(items: Iterable[TrafficStats | None]) -> TrafficFigures:
    """Combine several keys' figures into one, for a bundle row or a bundle total.

    Sums the accumulated totals of every key that has any — the group figure is
    the sum of what the parts show, so a subscription total can never disagree
    with the keys listed under it. The group is stale if any part is, and the
    mark then names the OLDEST confirmation among the stale parts: that is the
    point past which the sum stopped being complete.
    """
    figures = [traffic_figures(stats) for stats in items]
    known = [figure for figure in figures if figure.known]
    stale_times = [figure.last_success_at for figure in known if figure.stale and figure.last_success_at]
    return TrafficFigures(
        downloaded_bytes=sum(figure.downloaded_bytes for figure in known),
        uploaded_bytes=sum(figure.uploaded_bytes for figure in known),
        known=bool(known),
        stale=any(figure.stale for figure in known),
        last_success_at=min(stale_times) if stale_times else None,
        unavailable_reason=next(
            (figure.unavailable_reason for figure in known if figure.stale and figure.unavailable_reason),
            None,
        ),
    )


def traffic_stale_mark(figures: TrafficFigures) -> str:
    """The "these numbers are stale" note, or an empty string when they are fresh."""
    if not figures.stale:
        return ""
    if figures.last_success_at:
        return t("stats_stale_mark", at=format_msk_datetime(figures.last_success_at))
    return t("stats_stale_mark_no_time")


def traffic_figures_inline(figures: TrafficFigures) -> str:
    """One-line form: `↓ X · ↑ Y` plus the staleness note. For lists and rows."""
    if not figures.known:
        return t("stats_unavailable_short")
    body = f"↓ {format_bytes(figures.downloaded_bytes)} · ↑ {format_bytes(figures.uploaded_bytes)}"
    mark = traffic_stale_mark(figures)
    return f"{body} · {mark}" if mark else body


def traffic_figures_lines(figures: TrafficFigures) -> list[str]:
    """Block form: a labelled line per direction, then the confirmation time."""
    if not figures.known:
        lines = [t("stats_not_available_yet")]
        if figures.unavailable_reason:
            lines.append(f"{t('field_reason')}: {h(reason_said(figures.unavailable_reason))}")
        return lines
    lines = []
    if figures.stale:
        lines.append(t("stats_unavailable_now"))
    lines.append(f"{t('field_downloaded')}: {h(format_bytes(figures.downloaded_bytes))}")
    lines.append(f"{t('field_uploaded')}: {h(format_bytes(figures.uploaded_bytes))}")
    if figures.last_success_at:
        lines.append(f"{t('field_updated_at')}: {h(format_msk_datetime(figures.last_success_at))}")
    if figures.stale and figures.unavailable_reason:
        lines.append(f"{t('field_reason')}: {h(reason_said(figures.unavailable_reason))}")
    return lines


def traffic_stats_block(stats: TrafficStats | None) -> list[str]:
    """The traffic section of a key screen: a heading plus what is actually known.

    Three distinct states, never collapsed into one: measured (the counters), stale
    (the backend is unreachable *now* but earlier figures exist — shown with the
    time they were last confirmed) and never measured. Printing a stale number
    without saying it is stale is how a user reads a frozen counter as "the key is
    idle".
    """
    return [t("stats_block_title"), *traffic_figures_lines(traffic_figures(stats))]


def admin_stats_page_text(views: list[KeyTrafficStatsView], page: int, *, viewer_user_id: int) -> str:
    if not views:
        return t("stats_keys_empty")
    lines = [f"{t('stats_keys_title')} · page {page + 1}"]
    for view in views:
        stats = view.stats
        owner = view.owner
        owner_text = (
            format_user_display(owner.telegram_user_id, owner.username)
            if owner is not None
            else format_user_display(view.key.owner_user_id, view.key.username)
        )
        traffic = traffic_figures_inline(traffic_figures(stats))
        updated = ""
        if stats and stats.last_success_at:
            updated = t("stats_updated_fmt", at=format_msk_datetime(stats.last_success_at))
        elif stats and stats.last_attempt_at:
            updated = t("stats_attempt_fmt", at=format_msk_datetime(stats.last_attempt_at))
        label = key_display_label(view.key, viewer_user_id=viewer_user_id)
        line = (
            f"{h(key_type_label(view.key))} · {code(label)} · "
            f"{owner_text} · {h(traffic + updated)}"
        )
        note = key_note_for_viewer(view.key, viewer_user_id)
        if note and label != note:
            line += f" · {t('stats_note')}: {h(short_note(note))}"
        lines.append(line)
    return "\n".join(lines)


# XHTTP transport profiles offered for VLESS (HTTP) keys (callback suffixes).
XHTTP_PROFILE_CHOICES: tuple[str, ...] = ("base", "multi", "antisib")


def xhttp_profile_prompt() -> str:
    """Header plus each profile's name + description, from single-source i18n keys."""
    blocks = "\n\n".join(
        f"{t(f'xhttp_profile_{profile}_name')}\n{t(f'xhttp_profile_{profile}_desc')}"
        for profile in XHTTP_PROFILE_CHOICES
    )
    return f"{t('choose_xhttp_profile')}\n\n{blocks}"


def create_type_label(
    key_type: str,
    transport: str | None = None,
    profile: str | None = None,
    *,
    relay: str | None = None,
) -> str:
    """Human label for a key type + transport (+ xhttp profile, + relay marker)."""
    if key_type == VpnKeyType.AWG.value:
        return "AmneziaWG"
    if key_type == VpnKeyType.HYSTERIA2.value:
        return relay_label("Hysteria2", relay)
    if key_type == VpnKeyType.XRAY.value:
        if str(transport or "tcp").lower() != "http":
            return relay_label("VLESS (TCP)", relay)
        prof = str(profile or "base").lower()
        # base stays plain "VLESS (HTTP)" (regression-identical); the tuned
        # profiles append their short name so the user can tell them apart.
        if prof in ("multi", "antisib"):
            return relay_label(f"VLESS (HTTP) · {t(f'xhttp_profile_{prof}_name')}", relay)
        return relay_label("VLESS (HTTP)", relay)
    return key_type.upper()


def create_confirm_text(
    key_type: str,
    note: str | None,
    owner: User | None = None,
    expires_at: str | None = None,
    mtu: int | None = None,
    fingerprint: str | None = None,
    transport: str | None = None,
    profile: str | None = None,
    relay: str | None = None,
) -> str:
    lines = [
        t("create_confirm_title"),
        f"{t('field_type')}: {h(create_type_label(key_type, transport, profile, relay=relay))}",
        f"{t('field_note')}: {h(note or t('none'))}",
        f"{t('field_expires_at')}: {h(format_expiry_date(expires_at))}",
    ]
    if mtu is not None:
        lines.append(f"MTU: {h(str(mtu))}")
    if fingerprint is not None:
        lines.append(f"Fingerprint: {h(fingerprint)}")
    if owner is not None:
        lines.append(f"{t('field_owner')}: {format_user_display(owner.telegram_user_id, owner.username)}")
    return "\n".join(lines)


def note_confirm_text(key: VpnKey, note: str | None) -> str:
    return (
        f"{t('note_confirm_title')}\n"
        f"{t('note_confirm_key')}: {h(key_title(key))}\n"
        f"{t('note_confirm_new_note')}: {h(note or t('none'))}"
    )


def xray_config_text(config_text: str) -> str:
    return f"{config_text}\n\n{t('xray_config_hint')}"


def awg_config_text(config_text: str) -> str:
    return f"{config_text}\n\n{t('awg_config_hint')}"


def hysteria2_config_text(config_text: str) -> str:
    return f"{config_text}\n\n{t('hy2_config_hint')}"


def format_hysteria2_link(
    label: str,
    secret: str,
    *,
    host: str,
    port: int,
    sni: str,
    insecure: bool = False,
) -> str:
    """Build a ``hysteria2://`` client URI for a single issued key.

    The userinfo component is the single auth token (our per-key secret) — NOT a
    ``user:pass`` pair. Every interpolated value is percent-encoded via
    ``urllib.parse.quote`` so a label containing URL metacharacters cannot break
    the link. ``host``/``port``/``sni`` are the global server settings shared by
    every key. Plain QUIC (no salamander obfuscation) on UDP/443 — no obfs params.
    The server presents a valid cert for the SNI domain, so ``insecure`` defaults
    to off and is only added to the link when explicitly requested.
    """
    user = quote(secret, safe="")
    sni_q = quote(sni, safe="")
    label_q = quote(label, safe="")
    query = f"sni={sni_q}"
    if insecure:
        query += "&insecure=1"
    return f"hysteria2://{user}@{_uri_host(host)}:{port}/?{query}#{label_q}"


def _uri_host(host: str) -> str:
    """``host`` as a URI authority host: an IPv6 literal goes in brackets (RFC 3986)."""
    if host.startswith("[") and host.endswith("]"):
        return host
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return host
    return f"[{host}]" if parsed.version == 6 else host


def hysteria2_key_link(
    key: VpnKey, settings: Settings, relays: RelaySnapshot, *, style: NameStyle = NameStyle.SINGLE,
    name: str | None = None,
) -> str:
    """THE ``hysteria2://`` link of a key — what every hy2 entry point renders.

    :func:`format_hysteria2_link` above is the pure URI encoder and takes the host
    as given; this is where the host is chosen BY THE KEY: a direct key keeps
    ``HYSTERIA2_HOST``, a relay key gets its relay's ``host`` from *relays* (or
    :class:`services.relay.RelayUnavailable` when that relay is switched off or
    gone — never a silent fallback). Port, SNI and ``insecure`` are the server's
    own values either way — the relay forwards UDP/443 1:1, so ``sni`` stays
    ``HYSTERIA2_SNI`` and the certificate matches. The ``#fragment`` comes from
    :func:`services.key_naming.key_display_name`.
    """
    return format_hysteria2_link(
        name if name is not None else key_display_name(key, style, settings, relays),
        str(key.payload.get("secret") or ""),
        host=relay_link_host(relays, key.relay, direct_host=settings.hysteria2_host),
        port=settings.hysteria2_port,
        sni=settings.hysteria2_sni,
        insecure=settings.hysteria2_insecure,
    )


def proxy_section_separator() -> str:
    return "\n\n<b>━━━━━━━━━━━━━━━━</b>\n\n"


def socks5_proxy_text(payload: dict[str, object]) -> str:
    """The SOCKS5 access as the user gets it — the payload's address is the one it is
    reached at NOW (services/proxy_endpoint.py: the hub's IPv4 in the fallback mode)."""
    lines = [
        "<b>SOCKS5</b>",
        f"{t('proxy_field_host')}: {code(payload.get('host') or '')}",
        f"{t('proxy_field_port')}: {code(payload.get('port') or '')}",
        f"{t('proxy_field_login')}: {code(payload.get('login') or '')}",
        f"{t('proxy_field_password')}: {code(payload.get('password') or '')}",
        f"URL: {code(payload.get('url') or '')}",
    ]
    link = str(payload.get("tg_link") or "")
    if link.startswith("https://t.me/socks?"):
        # A link to tap, not one more value to copy: a bare «Telegram: <code>…</code>»
        # read as a Telegram key of its own and got mistaken for MTProto.
        lines.extend(["", f'<a href="{escape(link, quote=True)}">{h(t("socks5_tg_link"))}</a>'])
    return "\n".join(lines)


def mtproto_secret_class_line(secret_class: str) -> str:
    """The admin's view of MTPROTO_SECRET: its format, never the secret (Z04-039)."""
    key = {
        "plain": "mtproto_secret_class_plain",
        "dd": "mtproto_secret_class_dd",
        "ee": "mtproto_secret_class_ee",
        "invalid": "mtproto_secret_class_invalid",
    }.get(secret_class, "mtproto_secret_class_empty")
    return t("mtproto_secret_class_line", value=t(key))


def mtproto_proxy_text(payload: dict[str, object]) -> str:
    mode = str(payload.get("mode") or "static")
    mode_note = (
        t("mtproto_managed_note")
        if mode == "managed"
        else t("mtproto_static_note")
    )
    link_dd = str(payload.get("link_dd") or "")
    if link_dd:
        links = [
            t("mtproto_variant1"),
            code(payload.get("link") or ""),
            "",
            t("mtproto_variant2"),
            code(link_dd),
        ]
        notes = [t("mtproto_try_note"), mode_note]
    else:
        # A fake-TLS (ee) secret has no «dd» spelling: one link, no «try option 2»
        # (audit Z04-039).
        links = [t("mtproto_single_link"), code(payload.get("link") or "")]
        notes = [mode_note]
    return "\n".join(
        [
            "<b>Telegram MTProto Proxy</b>",
            "",
            *links,
            "",
            f"{t('proxy_field_host')}: {code(payload.get('host') or '')}",
            f"{t('proxy_field_port')}: {code(payload.get('port') or '')}",
            "",
            *notes,
        ]
    )


def proxy_access_text(accesses: list[ProxyAccess]) -> str:
    socks5 = next((access for access in accesses if access.access_type == ProxyAccessType.SOCKS5), None)
    mtproto = next((access for access in accesses if access.access_type == ProxyAccessType.MTPROTO), None)
    parts: list[str] = []
    if socks5 is not None:
        parts.append(socks5_proxy_text(socks5.payload))
    if mtproto is not None:
        parts.append(mtproto_proxy_text(mtproto.payload))
    if not parts:
        return t("proxy_no_accesses")
    return proxy_section_separator().join(parts)


def user_proxy_stats_text(stats: ProxyUserStats, available: "Availability") -> str:
    from bot.protocol_texts import proxy_traffic_note  # local import: see TYPE_CHECKING above

    lines = [t("proxy_user_stats_title")]
    if not stats.accesses:
        return "\n\n".join([lines[0], t("proxy_no_issued")])

    active_accesses = [access for access in stats.accesses if access.status == ProxyAccessStatus.ACTIVE]
    active_accesses.sort(key=lambda item: (_proxy_type_order(item.access_type), item.id))
    failed_accesses = [access for access in stats.accesses if access.status == ProxyAccessStatus.APPLY_FAILED]
    failed_accesses.sort(key=lambda item: (item.updated_at, item.created_at, item.id), reverse=True)
    recent_failed = failed_accesses[:3]
    hidden_failed = max(len(failed_accesses) - len(recent_failed), 0)

    lines.extend(["", t("proxy_active_header")])
    if active_accesses:
        for access in active_accesses:
            lines.append("")
            lines.extend(_proxy_stats_access_lines(access, include_id=True))
    else:
        lines.append("")
        lines.append(t("proxy_no_active"))

    if recent_failed:
        lines.append("")
        lines.append(t("proxy_recent_errors_header"))
        for access in recent_failed:
            lines.append(_proxy_stats_error_line(access))
    if hidden_failed > 0:
        lines.append("")
        lines.append(t("proxy_hidden_old", n=hidden_failed))
    shown_types = {
        _PROXY_TYPE_PROTOCOL[access.access_type]
        for access in (*active_accesses, *recent_failed)
        if access.access_type in _PROXY_TYPE_PROTOCOL
    }
    lines.extend(
        [
            "",
            t("proxy_traffic_header"),
            proxy_traffic_note(available, shown_types),
        ]
    )
    return "\n".join(lines)


_PROXY_TYPE_PROTOCOL: dict[ProxyAccessType, Protocol] = {
    ProxyAccessType.SOCKS5: Protocol.SOCKS5,
    ProxyAccessType.MTPROTO: Protocol.MTPROTO,
}


def admin_proxy_stats_text(stats: ProxyAdminStats) -> str:
    lines = [
        t("proxy_user_stats_title"),
        "",
        "<b>Aggregate summary</b>",
        f"• total proxy accesses: {h(stats.total_accesses)}",
        f"• active total: {h(stats.active_total)}",
        f"• active SOCKS5: {h(stats.active_socks5)}",
        f"• active MTProto: {h(stats.active_mtproto)}",
        f"• apply_failed: {h(stats.apply_failed)}",
        f"• failed total: {h(_admin_failed_total(stats))}",
        f"• revoked/inactive: {h(stats.revoked)}",
        f"• deleted: {h(stats.deleted)}",
        f"• pending: {h(stats.pending)}",
        f"• users with active proxies: {h(stats.users_with_active_proxies)}",
        f"• last issued: {h(_format_proxy_datetime(stats.last_issued_at))}",
        f"• last failed: {h(_format_proxy_datetime(stats.last_failed_at))}",
        "",
        "<b>By type/status</b>",
    ]
    for access_type in (ProxyAccessType.SOCKS5, ProxyAccessType.MTPROTO):
        lines.append(f"{h(_proxy_type_title(access_type))}:")
        status_counts = stats.type_status_counts.get(access_type, {})
        for status in _status_display_order():
            value = status_counts.get(status, 0)
            if value or status in {
                ProxyAccessStatus.ACTIVE,
                ProxyAccessStatus.APPLY_FAILED,
                ProxyAccessStatus.REVOKED,
                ProxyAccessStatus.DELETED,
            }:
                lines.append(f"• {h(status.value)}: {h(value)}")
    if stats.mtproto_mode_counts:
        lines.append("MTProto modes:")
        managed = stats.mtproto_mode_counts.get("managed", 0)
        static_shared = sum(
            value
            for mode, value in stats.mtproto_mode_counts.items()
            if mode != "managed"
        )
        lines.append(f"• managed: {h(managed)}")
        lines.append(f"• static/shared: {h(static_shared)}")

    lines.extend(["", "<b>Runtime status</b>"])
    runtime = stats.runtime
    if runtime is None:
        lines.append(t("proxy_runtime_unavailable"))
    else:
        lines.extend(
            [
                "<b>SOCKS5 / Dante</b>",
                f"• enabled: {h(_yes_no(runtime.socks5_enabled))}",
                f"• service active: {h(_runtime_value(runtime.socks5_systemd_active))}",
                f"• listening: {h(_runtime_value(runtime.socks5_port_listening))}",
                f"• host: {code(runtime.socks5_host or t('not_set'))}",
                f"• port: {code(runtime.socks5_port if runtime.socks5_port is not None else t('not_set'))}",
                "<b>MTProto</b>",
                f"• enabled: {h(_yes_no(runtime.mtproto_enabled))}",
                f"• service active: {h(_runtime_value(runtime.mtproto_systemd_active))}",
                f"• listening: {h(_runtime_value(runtime.mtproto_port_listening))}",
                f"• host: {code(runtime.mtproto_host or t('not_set'))}",
                f"• port: {code(runtime.mtproto_port if runtime.mtproto_port is not None else t('not_set'))}",
                f"• mode: {h(runtime.mtproto_mode)}",
                f"• runtime managed secrets: {h(_count_or_unavailable(runtime.mtproto_runtime_secret_count))}",
            ]
        )
        if runtime.mtproto_mode == "static":
            lines.append(mtproto_secret_class_line(runtime.mtproto_secret_class))

    lines.extend(["", "<b>Users</b>"])
    if not stats.users:
        lines.append(t("proxy_stats_no_users"))
    for row in stats.users:
        username = format_user_display(row.telegram_user_id, row.username)
        active = ", ".join(
            f"{_proxy_type_title(ref.access_type)} #{ref.id}"
            for ref in row.active_accesses
        ) or t("none")
        lines.extend(
            [
                f"👤 {code(row.telegram_user_id)} {username}",
                f"• active: {h(active)}",
                f"• failed: {h(row.failed_count)}",
                f"• last issued: {h(_format_proxy_datetime(row.last_proxy_issued_at))}",
            ]
        )
    if stats.hidden_users > 0:
        lines.append(t("proxy_stats_hidden_users", n=stats.hidden_users))
    lines.extend(["", t("proxy_stats_traffic_note")])
    return "\n".join(lines)


def _proxy_stats_access_lines(access: ProxyAccessStatsItem, *, include_id: bool) -> list[str]:
    title = _proxy_type_title(access.access_type)
    if include_id:
        title = f"{title} #{access.id}"
    lines = [
        f"<b>{h(title)}</b>",
        f"• {t('proxy_stat_status')}: {h(say_code('proxy_status', access.status.value))}",
        f"• {t('proxy_stat_issued')}: {h(_format_proxy_datetime(access.created_at))}",
    ]
    if access.activated_at:
        lines.append(f"• {t('proxy_stat_activated')}: {h(_format_proxy_datetime(access.activated_at))}")
    if access.last_shown_at:
        lines.append(f"• {t('proxy_stat_last_shown')}: {h(_format_proxy_datetime(access.last_shown_at))}")
    if access.revoked_at:
        lines.append(f"• {t('proxy_stat_revoked')}: {h(_format_proxy_datetime(access.revoked_at))}")
    if access.deleted_at:
        lines.append(f"• {t('proxy_stat_deleted')}: {h(_format_proxy_datetime(access.deleted_at))}")
    if access.access_type == ProxyAccessType.SOCKS5:
        if access.host:
            lines.append(f"• {t('proxy_field_host')}: {code(access.host)}")
        if access.port is not None:
            lines.append(f"• {t('proxy_field_port')}: {code(access.port)}")
        if access.login:
            lines.append(f"• {t('proxy_field_login')}: {code(access.login)}")
        return lines
    mode = access.mtproto_mode or "static"
    lines.append(f"• {t('proxy_stat_type')}: {h(_mtproto_mode(mode))}")
    if access.mtproto_source:
        lines.append(f"• {t('proxy_field_source')}: {code(access.mtproto_source)}")
    if access.secret_fingerprint:
        lines.append(f"• Fingerprint: {code(access.secret_fingerprint)}")
    if access.host:
        lines.append(f"• {t('proxy_field_host')}: {code(access.host)}")
    if access.port is not None:
        lines.append(f"• {t('proxy_field_port')}: {code(access.port)}")
    return lines


def _proxy_stats_error_line(access: ProxyAccessStatsItem) -> str:
    time_value = access.updated_at or access.created_at
    return (
        f"• {h(_proxy_type_title(access.access_type))} #{h(access.id)} — "
        f"{h(say_code('proxy_status', access.status.value))}, {h(_format_proxy_datetime(time_value))}"
    )


def _admin_failed_total(stats: ProxyAdminStats) -> int:
    failed_statuses = {
        ProxyAccessStatus.APPLY_FAILED,
        ProxyAccessStatus.REVOKE_FAILED,
        ProxyAccessStatus.DELETE_FAILED,
    }
    return sum(
        value
        for status_counts in stats.type_status_counts.values()
        for status, value in status_counts.items()
        if status in failed_statuses
    )


def _format_proxy_datetime(value: str | None) -> str:
    if not value:
        return t("no_data")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return str(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _proxy_type_title(access_type: ProxyAccessType) -> str:
    if access_type == ProxyAccessType.SOCKS5:
        return "SOCKS5"
    return "MTProto"


def _proxy_type_order(access_type: ProxyAccessType) -> int:
    if access_type == ProxyAccessType.SOCKS5:
        return 0
    if access_type == ProxyAccessType.MTPROTO:
        return 1
    return 2


def _runtime_value(value: bool | None) -> str:
    if value is None:
        return t("unavailable")
    return t("word_yes" if value else "word_no")


def _yes_no(value: bool) -> str:
    return t("word_yes" if value else "word_no")


def _count_or_unavailable(value: int | None) -> str:
    return str(value) if value is not None else t("unavailable")


def _mtproto_mode(mode: str) -> str:
    return t("proxy_mode_managed" if mode == "managed" else "proxy_mode_static")


def _status_display_order() -> tuple[ProxyAccessStatus, ...]:
    return (
        ProxyAccessStatus.PENDING_APPLY,
        ProxyAccessStatus.ACTIVE,
        ProxyAccessStatus.APPLY_FAILED,
        ProxyAccessStatus.PENDING_REVOKE,
        ProxyAccessStatus.REVOKED,
        ProxyAccessStatus.REVOKE_FAILED,
        ProxyAccessStatus.INACTIVE,
        ProxyAccessStatus.PENDING_DELETE,
        ProxyAccessStatus.DELETE_FAILED,
        ProxyAccessStatus.DELETED,
    )


def proxy_admin_combined_text(
    lifecycle: ProxyLifecycleStats,
    stats: ProxyAdminStats,
    *,
    module_off: frozenset[str] = frozenset(),
) -> str:
    """The admin proxy screen.

    ``module_off`` names the proxies («socks5», «mtproto») whose runtime module
    toggle is off. ``enabled`` alone reflects only the ``.env`` flag; without the
    marker the screen said «enabled: yes» for a proxy the «Модули протоколов»
    panel shows as switched off.
    """
    lines = [t("proxy_admin_title")]
    runtime = stats.runtime

    lines.extend(["", "<b>SOCKS5 / Dante</b>"])
    if "socks5" in module_off:
        lines.append(t("proxy_admin_module_off"))
    if runtime is not None:
        lines.append(t("proxy_admin_enabled", value=h(_yes_no(runtime.socks5_enabled))))
        if runtime.socks5_enabled:
            lines.append(t("proxy_admin_address", host=code(runtime.socks5_host or t("not_set")),
                           port=code(runtime.socks5_port if runtime.socks5_port is not None else t("not_set"))))
            lines.append(t("proxy_admin_service", service=h(_runtime_value(runtime.socks5_systemd_active)),
                           listening=h(_runtime_value(runtime.socks5_port_listening))))
    lines.append(t("proxy_admin_issued", issued=h(lifecycle.socks5_issued), active=h(lifecycle.socks5_active),
                   revoked=h(lifecycle.socks5_revoked)))
    pending_statuses = frozenset({ProxyAccessStatus.PENDING_APPLY, ProxyAccessStatus.PENDING_REVOKE, ProxyAccessStatus.PENDING_DELETE})
    failed_statuses = frozenset({ProxyAccessStatus.APPLY_FAILED, ProxyAccessStatus.REVOKE_FAILED, ProxyAccessStatus.DELETE_FAILED})
    socks5_counts = stats.type_status_counts.get(ProxyAccessType.SOCKS5, {})
    socks5_pending = sum(v for s, v in socks5_counts.items() if s in pending_statuses)
    socks5_failed = sum(v for s, v in socks5_counts.items() if s in failed_statuses)
    socks5_deleted = socks5_counts.get(ProxyAccessStatus.DELETED, 0)
    if socks5_pending:
        lines.append(t("proxy_admin_pending", n=h(socks5_pending)))
    if socks5_deleted:
        lines.append(t("proxy_admin_deleted", n=h(socks5_deleted)))
    if socks5_failed:
        lines.append(t("proxy_admin_failed", n=h(socks5_failed)))

    lines.extend(["", "<b>MTProto</b>"])
    if "mtproto" in module_off:
        lines.append(t("proxy_admin_module_off"))
    if runtime is not None:
        lines.append(t("proxy_admin_enabled", value=h(_yes_no(runtime.mtproto_enabled))))
        if runtime.mtproto_enabled:
            lines.append(t("proxy_admin_mode", value=h(_mtproto_mode(runtime.mtproto_mode))))
            if runtime.mtproto_mode == "static":
                lines.append(mtproto_secret_class_line(runtime.mtproto_secret_class))
            lines.append(t("proxy_admin_address", host=code(runtime.mtproto_host or t("not_set")),
                           port=code(runtime.mtproto_port if runtime.mtproto_port is not None else t("not_set"))))
            lines.append(t("proxy_admin_service", service=h(_runtime_value(runtime.mtproto_systemd_active)),
                           listening=h(_runtime_value(runtime.mtproto_port_listening))))
    lines.append(t("proxy_admin_issued_mtproto", issued=h(lifecycle.mtproto_issued), active=h(lifecycle.mtproto_active),
                   deactivated=h(lifecycle.mtproto_deactivated)))
    if lifecycle.mtproto_managed_issued:
        lines.append(t("proxy_admin_managed", issued=h(lifecycle.mtproto_managed_issued),
                       active=h(lifecycle.mtproto_managed_active), revoked=h(lifecycle.mtproto_managed_revoked)))
    if lifecycle.mtproto_legacy_static:
        lines.append(t("proxy_admin_static", n=h(lifecycle.mtproto_legacy_static)))
    if runtime is not None and runtime.mtproto_runtime_secret_count is not None:
        lines.append(t("proxy_admin_runtime_secrets", n=h(runtime.mtproto_runtime_secret_count)))
    mtproto_counts = stats.type_status_counts.get(ProxyAccessType.MTPROTO, {})
    mtproto_pending = sum(v for s, v in mtproto_counts.items() if s in pending_statuses)
    mtproto_failed = sum(v for s, v in mtproto_counts.items() if s in failed_statuses)
    mtproto_deleted = mtproto_counts.get(ProxyAccessStatus.DELETED, 0)
    if mtproto_pending:
        lines.append(t("proxy_admin_pending", n=h(mtproto_pending)))
    if mtproto_deleted:
        lines.append(t("proxy_admin_deleted", n=h(mtproto_deleted)))
    if mtproto_failed:
        lines.append(t("proxy_admin_failed", n=h(mtproto_failed)))

    lines.extend(["", t("proxy_admin_users_header")])
    if stats.last_issued_at:
        lines.append(t("proxy_admin_last_issued", at=h(_format_proxy_datetime(stats.last_issued_at))))
    if not stats.users:
        lines.append(t("proxy_stats_no_users"))
    for row in stats.users:
        username = format_user_display(row.telegram_user_id, row.username)
        active = ", ".join(
            f"{_proxy_type_title(ref.access_type)} #{ref.id}"
            for ref in row.active_accesses
        ) or t("none")
        lines.append(f"👤 {code(row.telegram_user_id)} {username}")
        lines.append(t("proxy_admin_user_active", value=h(active)))
        if row.failed_count:
            lines.append(t("proxy_admin_user_failed", n=h(row.failed_count)))
    if stats.hidden_users > 0:
        lines.append(t("proxy_stats_hidden_users", n=stats.hidden_users))
    lines.extend(["", t("proxy_stats_traffic_note")])
    return "\n".join(lines)


def backend_diagnostics_text(
    statuses: tuple[BackendHealthStatus, ...],
    *,
    mtproto_mode: str = "static",
    skipped_revocation_count: int = 0,
) -> str:
    lines = [
        "<b>Backend diagnostics</b>",
        "",
        "DEGRADED blocks only the affected backend create/revoke/delete/reconcile operations.",
        "Other backends continue working unless they are also degraded.",
        "",
    ]
    for status in statuses:
        if status.uninstalled:
            lines.append(f"{h(status.label)}: <b>UNINSTALLED</b> — {h(t('module_status_uninstalled_short'))}")
            continue
        state = "DEGRADED" if status.degraded else "OK"
        lines.append(f"{h(status.label)}: <b>{state}</b>")
        if status.reason:
            lines.append(f"• reason: {h(_redact_diagnostic_reason(status.reason))}")
    lines.append("")
    if skipped_revocation_count:
        lines.append(
            f"⚠️ Skipped revocations (degraded backend, since last restart): {skipped_revocation_count}"
        )
        lines.append("")
    if mtproto_mode == "managed":
        lines.append("MTProto mode: managed, per-user server-side revoke removes only that user's secret.")
    else:
        lines.append("MTProto mode: static/shared, per-user server-side revoke is impossible until the shared secret is rotated.")
    return "\n".join(lines)


_STATUS_ICONS: dict[str, str] = {
    "ok": "✓",
    "warning": "⚠",
    "degraded": "✗",
    "failed": "✗",
}


def system_diagnostics_text(
    result: HealthCheckResult,
    *,
    disabled_modules: list[ProtocolModule] | None = None,
) -> str:
    ts = result.timestamp[:19].replace("T", " ") + " UTC"
    lines = [
        t("diag_title", overall=h(say_code("health", result.overall))),
        f"<i>{h(ts)}</i>",
        "",
    ]
    for item in result.checks:
        icon = _STATUS_ICONS.get(item.status, "?")
        lines.append(f"{icon} {h(say(item.message))}")
        if item.details:
            lines.append(f"  └ {h(say(item.details))}")
    if disabled_modules:
        lines.append("")
        lines.append(t("diag_disabled_modules"))
        for m in disabled_modules:
            label = PROTOCOL_DISPLAY.get(m.name, m.name)
            if m.uninstalled_at:
                ts_part = f" ({m.uninstalled_at[:10]})"
                lines.append(f"🗑 {h(label)}: {h(t('module_status_uninstalled_short'))}{h(ts_part)}")
                continue
            ts_part = t("diag_module_disabled_since", date=m.disabled_at[:10]) if m.disabled_at else ""
            lines.append(f"✗ {h(label)}: {h(t('diag_module_disabled'))}{h(ts_part)}")
    return "\n".join(lines)


def announcement_batches_text(batches: list[AnnouncementBatch]) -> str:
    if not batches:
        return t("announce_batches_empty")
    lines = [t("announce_batches_title")]
    for batch in batches:
        pending = max(batch.total_count - batch.success_count - batch.failed_count - batch.skipped_count, 0)
        # skipped_count includes the recipients who blocked the bot; they get their
        # own line (Z02-023), the other skips stay under «Пропущено».
        blocked = min(batch.blocked_count, batch.skipped_count)
        entry = [
            "",
            t("announce_batch_title", id=h(batch.id)),
            f"{t('field_status')}: {h(say_code('batch_status', batch.status))}",
            f"{t('announce_batch_total')}: {h(batch.total_count)}",
            f"{t('announce_batch_sent')}: {h(batch.success_count)}",
            f"{t('announce_batch_failed')}: {h(batch.failed_count)}",
            f"{t('announce_batch_skipped')}: {h(batch.skipped_count - blocked)}",
            f"{t('announce_batch_blocked')}: {h(blocked)}",
            f"{t('announce_batch_pending')}: {h(pending)}",
            f"{t('field_created')}: {h(format_msk_datetime(batch.created_at))}",
            f"{t('field_updated')}: {h(format_msk_datetime(batch.updated_at))}",
        ]
        if batch.scheduled_at:
            entry.append(f"{t('announce_batch_scheduled')}: {h(format_msk_datetime(batch.scheduled_at))}")
        lines.extend(entry)
    return "\n".join(lines)


def _redact_diagnostic_reason(value: str, limit: int = 180) -> str:
    return _redact(value, limit)


def access_request_text(request: AccessRequest) -> str:
    username = f"@{request.username}" if request.username else t("not_specified")
    return (
        f"{t('request_title', id=request.id)}\n"
        f"{t('field_tg_id')}: {code(request.telegram_user_id)}\n"
        f"{t('field_username')}: {h(username)}\n"
        f"{t('field_status')}: {h(say_code('request_status', request.status.value))}\n"
        f"{t('field_created')}: {h(format_msk_datetime(request.requested_at))}"
    )


def access_request_decision_confirm_text(request: AccessRequest, action: str) -> str:
    action_text = t("decision_confirm_approve") if action == "approve" else t("decision_confirm_reject")
    username = f"@{request.username}" if request.username else t("not_specified")
    return (
        f"{t('decision_confirm_title', action=action_text)}\n"
        f"{t('field_tg_id')}: {code(request.telegram_user_id)}\n"
        f"{t('field_username')}: {h(username)}\n"
        f"{t('field_status')}: {h(say_code('request_status', request.status.value))}\n"
        f"{t('field_created')}: {h(format_msk_datetime(request.requested_at))}"
    )


def access_requests_page_text(requests: list[AccessRequest], page: int) -> str:
    if not requests:
        return t("requests_page_empty")
    return t("requests_page_title", page=page + 1) + "\n\n" + "\n\n".join(access_request_text(req) for req in requests)


def user_card_text(
    user: User,
    keys: list[VpnKey] | None = None,
    stats_by_key_id: dict[int, TrafficStats] | None = None,
    *,
    viewer_user_id: int | None = None,
    traffic: OwnerTrafficSummary | None = None,
) -> str:
    username = f"@{user.username}" if user.username else t("not_specified")
    lines = [
        t("user_card_title"),
        f"{t('field_tg_id')}: {code(user.telegram_user_id)}",
        f"{t('field_username')}: {h(username)}",
        f"{t('field_role')}: {h(role_text(user.role))}",
        f"{t('field_updated')}: {h(format_msk_datetime(user.updated_at))}",
    ]
    if user.note:
        lines.append(f"{t('field_note')}: {h(user.note)}")
    if traffic is not None:
        # Both scopes, over ALL of the owner's keys — the per-key list below is
        # paginated and its figures do not add up to these on purpose.
        lines.append("")
        lines.extend(owner_traffic_lines(traffic))
    if keys is not None:
        lines.append("")
        lines.append(t("user_keys_title"))
        if not keys:
            lines.append(t("user_no_keys"))
        else:
            stats_by_key_id = stats_by_key_id or {}
            for key in keys:
                stats = stats_by_key_id.get(key.id)
                key_traffic = ""
                if stats is not None:
                    key_traffic = f" · {traffic_figures_inline(traffic_figures(stats))}"
                lines.append(
                    f"{h(key_type_label(key))} · "
                    f"{code(key_display_label(key, viewer_user_id=viewer_user_id))}{key_traffic}"
                )
    return "\n".join(lines)


def block_user_confirm_text(user: User, key_count: int) -> str:
    username = f"@{user.username}" if user.username else t("not_specified")
    return (
        f"{t('block_confirm_title')}\n"
        f"{t('field_tg_id')}: {code(user.telegram_user_id)}\n"
        f"{t('field_username')}: {h(username)}\n"
        f"{t('field_name')}: {h(user.first_name or t('not_specified'))}\n"
        f"{t('field_current_role')}: {h(role_text(user.role))}\n"
        f"{t('block_keys_to_check', count=key_count)}\n\n"
        f"{t('block_action_warning')}"
    )


def unblock_user_confirm_text(warning: UnblockUserWarning) -> str:
    user = warning.user
    username = f"@{user.username}" if user.username else t("not_specified")
    lines = [
        t("unblock_confirm_title"),
        f"{t('field_tg_id')}: {code(user.telegram_user_id)}",
        f"{t('field_username')}: {h(username)}",
        f"{t('field_name')}: {h(user.first_name or t('not_specified'))}",
        f"{t('field_current_role')}: {h(role_text(user.role))}",
    ]
    if warning.has_warning:
        lines.extend(
            [
                "",
                t("unblock_manual_check"),
                t("unblock_manual_check_desc"),
            ]
        )
        for reason in warning.reasons:
            lines.append(f"• {h(reason)}")
        if warning.last_block_error_at:
            lines.append(t("unblock_warning_last_error", at=format_msk_datetime(warning.last_block_error_at)))
        lines.append(t("unblock_no_auto_fix"))
    else:
        lines.extend(["", t("unblock_confirm_success")])
    return "\n".join(lines)


def unblock_user_success_text(warning: UnblockUserWarning) -> str:
    text = t("unblock_success")
    if not warning.has_warning:
        return text
    return text + "\n\n" + t("unblock_vpn_check_warning")


def users_page_text(users: list[User], page: int, key_counts: dict[int, int] | None = None) -> str:
    if not users:
        return f"{t('users_title')}\n\n{t('users_empty')}"
    lines = [t("users_page_title", page=page + 1)]
    key_counts = key_counts or {}
    for user in users:
        username = format_user_display(user.telegram_user_id, user.username)
        key_count = key_counts.get(user.telegram_user_id, 0)
        lines.append(
            f"{code(user.telegram_user_id)} · {username} · {h(role_text(user.role))} · {t('users_key_count')}: {key_count}"
        )
    return "\n".join(lines)


def audit_page_text(items: list[dict[str, object]], page: int, users: dict[int, User] | None = None) -> str:
    if not items:
        return f"{t('audit_title')}\n\n{t('audit_empty')}"
    lines = [t("audit_page_title", page=page + 1)]
    users = users or {}
    for item in items:
        lines.append(_human_audit_line(item, users))
    return "\n".join(lines)


def _human_audit_line(item: dict[str, object], users: dict[int, User]) -> str:
    actor_id = item.get("actor_user_id")
    actor: User | None = users.get(int(actor_id)) if actor_id is not None else None  # type: ignore[call-overload]
    actor_text = (
        format_user_display(actor.telegram_user_id, actor.username)
        if actor is not None
        else format_user_display(int(actor_id), None) if actor_id is not None else t("audit_system")  # type: ignore[call-overload]
    )
    action = str(item.get("action") or "")
    details = item.get("details")
    details_dict = details if isinstance(details, dict) else {}
    label = h(str(details_dict.get("label") or details_dict.get("email_label") or details_dict.get("key_label") or ""))
    owner_user_id = details_dict.get("owner_user_id")
    owner_username = details_dict.get("owner_username")
    owner_text = format_user_display(
        int(owner_user_id) if owner_user_id is not None else None,
        str(owner_username) if owner_username else None,
    )
    owner_suffix = ""
    if owner_user_id is not None and actor_id is not None and int(owner_user_id) != int(actor_id):  # type: ignore[call-overload]
        owner_suffix = t("audit_owner_suffix", owner=owner_text)
    time_text = h(format_msk_datetime(str(item.get("created_at") or "")))
    if action == "xray_key_created":
        suffix = (t("audit_created_xray", label=label) if label else t("audit_created_xray_nolabel")) + owner_suffix
    elif action == "awg_key_created":
        suffix = (t("audit_created_awg", label=label) if label else t("audit_created_awg_nolabel")) + owner_suffix
    elif action == "stats_viewed":
        target_user_id = details_dict.get("target_user_id")
        target_username = details_dict.get("target_username")
        target_text = format_user_display(
            int(target_user_id) if target_user_id is not None else None,
            str(target_username) if target_username else None,
        )
        suffix = t("audit_viewed_user_stats", user=target_text)
    elif action == "user_role_changed":
        suffix = t("audit_changed_role")
    elif action == "user_blocked":
        suffix = t("audit_blocked_user")
    elif action == "user_unblocked":
        suffix = t("audit_unblocked_user")
    elif action == "access_requested":
        if details_dict.get("repeat_after_block"):
            suffix = t("audit_access_request_repeat")
        else:
            suffix = t("audit_access_request")
    elif action == "access_approved":
        suffix = t("audit_access_approved")
    elif action == "access_rejected":
        suffix = t("audit_access_rejected")
    else:
        suffix = t("audit_action_generic", action=h(action))
    return f"{time_text} — {actor_text}{suffix}"


def dashboard_traffic_lines(snap: DashboardSnapshot) -> list[str]:
    """Render the dashboard's «📊 Трафик» block.

    Every figure is ↓ + ↑ and includes deleted keys: the lifetime total, the
    average and the top come from the totals plus deleted_key_traffic_archive,
    the windows from traffic_hourly (whose buckets outlive their keys). Each
    figure names its period — "all time" or "Nд" — because the personal cabinet
    shows the same account under other scopes, and an unlabelled number is what
    once made the two screens look like they disagreed. The top is one sorted
    number per user (a ↓/↑ split would make the row unreadable).
    """
    t_ = snap.traffic
    lines = [
        t("dashboard_traffic_title"),
        t(
            "dashboard_traffic_total",
            total=h(format_bytes(t_.total_bytes)),
            xray=h(format_bytes(t_.xray_bytes)),
            awg=h(format_bytes(t_.awg_bytes)),
            hy2=h(format_bytes(t_.hysteria2_bytes)),
        ),
        t("dashboard_traffic_period"),
    ]
    windows = snap.traffic_windows
    if windows.empty:
        lines.append(t("dashboard_traffic_no_data"))
    else:
        days = list(TRAFFIC_WINDOW_DAYS)
        for start in range(0, len(days), 3):
            lines.append(
                "    "
                + " · ".join(
                    t("dashboard_traffic_window", days=d, value=h(format_bytes(windows.bytes_by_days[d])))
                    for d in days[start : start + 3]
                )
            )
        if windows.history_starts_inside and windows.first_hour_utc is not None:
            since = datetime.fromtimestamp(windows.first_hour_utc * 3600, tz=timezone.utc)
            lines.append(t("dashboard_traffic_since", since=h(since.strftime("%d.%m.%Y %H:%M"))))
    lines.append(t("dashboard_traffic_avg", avg=h(format_bytes(t_.avg_per_key_bytes))))
    if snap.top_users:
        lines.append(t("dashboard_traffic_top"))
        for entry in snap.top_users:
            name = f"@{entry.username}" if entry.username else f"id{entry.user_id}"
            lines.append(f"    {h(name)} {h(format_bytes(entry.total_bytes))}")
    return lines


def dashboard_text(snap: DashboardSnapshot) -> str:
    # refreshed_at is already in the display zone; the label says which (Z04-044).
    lines: list[str] = [t("dashboard_title", time=h(t("fmt_msk_datetime", value=snap.refreshed_at))), ""]

    # Users
    approved = snap.users_by_role.get("APPROVED_USER", 0)
    pending = snap.users_by_role.get("PENDING_USER", 0)
    blocked = snap.users_by_role.get("BLOCKED_USER", 0)
    moderators = snap.users_by_role.get("MODERATOR", 0)
    superadmins = snap.users_by_role.get("SUPERADMIN", 0)
    total_users = sum(snap.users_by_role.values())
    lines += [
        t("dashboard_users_header"),
        t("dashboard_users_total", total=h(total_users), approved=h(approved), pending=h(pending), blocked=h(blocked)),
    ]
    if moderators or superadmins:
        lines.append(t("dashboard_users_staff", moderators=h(moderators), admins=h(superadmins)))
    lines.append(t("dashboard_users_new", d7=h(snap.new_users_7d), d30=h(snap.new_users_30d)))
    lines.append(t("dashboard_users_with_keys", count=h(snap.users_with_active_keys)))
    attention_parts = []
    if snap.pending_access_requests:
        attention_parts.append(t("dashboard_attention_requests", count=snap.pending_access_requests))
    if snap.pending_trial_requests:
        attention_parts.append(t("dashboard_attention_trials", count=snap.pending_trial_requests))
    if attention_parts:
        lines.append("  " + " | ".join(attention_parts))
    lines.append("")

    # Keys
    k = snap.keys
    stuck = "⚠️ " + str(k.stuck) if k.stuck else "0"
    lines += [
        t("dashboard_keys_header"),
        t(
            "dashboard_keys_active",
            active=h(k.active),
            xray=h(k.xray_active),
            awg=h(k.awg_active),
            hy2=h(k.hysteria2_active),
            total=h(k.total),
        ),
        t("dashboard_keys_expiring", d7=h(k.expiring_7d), d30=h(k.expiring_30d)),
        t("dashboard_keys_stuck", stuck=stuck, avg=h(f"{k.avg_per_user:.1f}")),
        "",
    ]

    # Traffic
    lines += dashboard_traffic_lines(snap)
    lines.append("")

    # Proxy
    lines += [
        t("dashboard_proxy_header"),
        f"  SOCKS5: {h(snap.active_socks5)} | MTProto: {h(snap.active_mtproto)}",
    ]
    if snap.stuck_proxies:
        lines.append(t("dashboard_proxy_stuck", count=snap.stuck_proxies))
    lines.append("")

    # System
    health_parts = []
    for s in snap.backend_health:
        icon = "✅" if not s.degraded else "⚠️"
        health_parts.append(f"{icon} {h(s.label)}")
    w = snap.warp
    warp_str = t("dashboard_warp_on") if w.enabled else t("dashboard_warp_off")
    if w.enabled:
        warp_str += t("dashboard_warp_tunnel", state="↑" if w.tunnel_up else "↓")
        if w.fail_streak:
            warp_str += t("dashboard_warp_errors", count=w.fail_streak)
    lines += [
        t("dashboard_system_header"),
        "  " + " | ".join(health_parts),
        t("dashboard_warp_db", warp=h(warp_str), db=h(format_bytes(snap.db_size_bytes))),
    ]
    if snap.last_backup_at is not None:
        from datetime import timezone as _tz
        now_dt = datetime.now(_tz.utc)
        delta = now_dt - snap.last_backup_at.replace(tzinfo=_tz.utc) if snap.last_backup_at.tzinfo is None else now_dt - snap.last_backup_at
        hours = int(delta.total_seconds() // 3600)
        if hours < 1:
            backup_age = t("dashboard_age_minutes", n=int(delta.total_seconds() // 60))
        elif hours < 24:
            backup_age = t("dashboard_age_hours", n=hours)
        else:
            backup_age = t("dashboard_age_days", n=hours // 24)
        lines.append(t("dashboard_backup_last", age=h(backup_age)))
    else:
        lines.append(t("dashboard_backup_none"))
    lines.append("")

    # Activity
    recent_actions = []
    for audit_entry in snap.recent_audit_entries[:3]:
        action = str(audit_entry.get("action") or "")
        recent_actions.append(h(action))
    lines += [
        t("dashboard_activity_header"),
        t("dashboard_activity_audit", d1=h(snap.audit_count_24h), d7=h(snap.audit_count_7d)),
        t("dashboard_activity_announcements", count=h(snap.announcements_30d)),
    ]
    if recent_actions:
        lines.append(t("dashboard_activity_recent"))
        for action in recent_actions:
            lines.append(f"    {action}")

    return "\n".join(lines)


_BAR_WIDTH = 10
_SPARKLINE_CHARS = "▁▂▃▄▅▆▇█"


def _usage_bar(percent: float, width: int = _BAR_WIDTH) -> str:
    """Render a 10-cell usage bar: white squares filled, red at ≥90 %, black empty."""
    percent = max(0.0, min(100.0, percent))
    filled = round(percent / 100 * width)
    glyph = "🟥" if percent >= 90 else "⬜"
    return glyph * filled + "⬛" * (width - filled)


def _sparkline(values: tuple[float, ...]) -> str:
    """Render a series as Unicode block glyphs scaled to the window's own peak."""
    if not values:
        return ""
    peak = max(values)
    if peak <= 0:
        return _SPARKLINE_CHARS[0] * len(values)
    last = len(_SPARKLINE_CHARS) - 1
    return "".join(_SPARKLINE_CHARS[min(last, int(value / peak * last))] for value in values)


def _format_uptime(seconds: float) -> str:
    """Render an uptime duration as ``Xд Yч Zм`` in the reader's language (omitting zero leading units)."""
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts: list[str] = []
    if days:
        parts.append(t("uptime_days", n=days))
    if hours or days:
        parts.append(t("uptime_hours", n=hours))
    parts.append(t("uptime_minutes", n=minutes))
    return " ".join(parts)


_TREND_ARROW = {"up": "↑", "down": "↓", "flat": "→"}


def _online_clients_line(online: OnlineClients) -> str:
    no_data = t("no_data")
    if not online.available:
        return f"🔗 {t('server_status_online_label')}: {h(t('server_status_online_collecting'))}"
    total = no_data if online.total is None else str(online.total)
    wg = no_data if online.wg is None else str(online.wg)
    xray = no_data if online.xray is None else str(online.xray)
    parts = f"WG: {h(wg)} · Xray: {h(xray)}"
    # Only surface the Hysteria2 leg when the Traffic Stats API is configured
    # (otherwise online.hysteria2 is None and a count would be misleading).
    if online.hysteria2 is not None:
        parts += f" · Hy2: {h(str(online.hysteria2))}"
    return (
        f"🔗 {t('server_status_online_label')}: <b>{h(total)}</b>"
        f"  ({parts})"
    )


def _detailed_lines(status: ServerStatus) -> list[str]:
    """Build the extra detailed-metrics block (uptime, load average, net trends).

    Order within the block: uptime first, then the load average, then the
    network avg/peak/trend figures and the sparkline.
    """
    lines: list[str] = [""]
    if status.uptime_seconds is not None:
        lines.append(f"⏱ {t('server_status_uptime_label')}: {h(_format_uptime(status.uptime_seconds))}")
    if status.load1 is not None and status.load5 is not None and status.load15 is not None:
        if status.cpu_count and status.cpu_count > 0:
            # Normalise each load average by the CPU count so all three read as a
            # percentage of total CPU capacity (100% == every core fully busy).
            load = " / ".join(
                f"{val / status.cpu_count * 100:.0f}%"
                for val in (status.load1, status.load5, status.load15)
            )
        else:
            # No CPU count to normalise against — fall back to the raw figures.
            load = f"{status.load1:.2f} / {status.load5:.2f} / {status.load15:.2f}"
        lines.append(f"📈 {t('server_status_loadavg_label')}: {h(load)}")
    if status.net_in_avg is not None and status.net_out_avg is not None:
        in_arrow = _TREND_ARROW.get(status.net_in_trend or "flat", "→")
        out_arrow = _TREND_ARROW.get(status.net_out_trend or "flat", "→")
        avg_label = t("server_status_net_avg")
        peak_label = t("server_status_net_peak")
        lines.append(
            f"📥 {avg_label} {status.net_in_avg:.2f} {in_arrow}"
            f"  {peak_label} {status.net_in_peak or 0.0:.2f} Mbps"
        )
        lines.append(
            f"📤 {avg_label} {status.net_out_avg:.2f} {out_arrow}"
            f"  {peak_label} {status.net_out_peak or 0.0:.2f} Mbps"
        )
    if status.net_sparkline:
        lines.append(_sparkline(status.net_sparkline))
    return lines


def server_status_text(status: ServerStatus, online: OnlineClients) -> str:
    """Render the real-time server status panel (CPU, RAM, disk, network)."""
    no_data = t("no_data")

    cpu = f"{status.cpu_percent:.1f}%" if status.cpu_available else no_data
    cpu_bar = _usage_bar(status.cpu_percent) if status.cpu_available else ""
    if status.ram_total_gb > 0:
        ram = f"{status.ram_used_gb:.2f} GB / {status.ram_total_gb:.2f} GB"
        ram_bar = _usage_bar(status.ram_used_gb / status.ram_total_gb * 100)
    else:
        ram = no_data
        ram_bar = ""
    if status.disk_total_gb > 0:
        disk = t("server_status_disk_value", used=f"{status.disk_used_gb:.2f}", total=f"{status.disk_total_gb:.2f}")
    else:
        disk = no_data
    if status.swap_total_gb > 0:
        swap = f"{status.swap_used_gb:.2f} GB / {status.swap_total_gb:.2f} GB"
    else:
        swap = t("server_status_swap_off")
    net_in = f"{status.net_in_mbps:.2f} Mbps" if status.net_available else no_data
    net_out = f"{status.net_out_mbps:.2f} Mbps" if status.net_available else no_data

    # Timestamp of the snapshot itself (set by the background sampler), so the
    # mark freezes when the sampler stalls instead of tracking render time. A
    # cold cache or a status built without a time renders no mark at all.
    title = f"<b>📊 {t('server_status_title')}</b>"
    if status.sampled_at is not None:
        updated = t("server_status_updated_at", time=h(format_msk_time(status.sampled_at)))
        title = f"{title}  <i>{updated}</i>"

    cpu_line = f"⚙️ CPU: {h(cpu)}"
    if status.cpu_available:
        # After the plain CPU%, show in parentheses the share consumed by the
        # hypervisor (the /proc/stat "steal" counter). Shown only here.
        cpu_line += f" ({t('server_status_cpu_hypervisor')}: {status.cpu_steal_percent:.1f}%)"
    lines = [
        title,
        "",
        cpu_line,
    ]
    if cpu_bar:
        lines.append(cpu_bar)
    lines.append(f"🧠 RAM: {h(ram)}")
    if ram_bar:
        lines.append(ram_bar)
    lines.append(f"💾 {t('server_status_disk_label')}: {h(disk)}")
    lines.append(f"🔁 {t('server_status_swap_label')}: {h(swap)}")
    lines.append("")
    lines.append(_online_clients_line(online))
    lines.append("")
    lines.append(f"🌐 {t('server_status_network_label')}:")
    lines.append(f"📥 {t('server_status_net_in')}: {h(net_in)}")
    lines.append(f"📤 {t('server_status_net_out')}: {h(net_out)}")
    if status.detailed_enabled:
        lines.extend(_detailed_lines(status))
    return "\n".join(lines)
