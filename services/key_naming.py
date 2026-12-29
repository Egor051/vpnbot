"""Display names of VPN keys — the ``#fragment`` a client shows for a link.

There is exactly ONE function that assembles a display name,
:func:`key_display_name`, and every path that puts a key's name into a link goes
through it: the bot's config screen and QR (single key), the create wizard, the
cached ``public_payload.link``, and the subscription renderer (both bundle
kinds). Nothing assembles a name in place, so the rules below cannot drift
between the per-key screen and the subscription.

The name is display-only. ``email_label`` — Xray's client email, the hy2 auth
id, the key the traffic stats and anomaly detection match on — is never
changed; the name is derived from it at render time.

Rules (``[<relay label>]`` is present only for a relay key, and is the
``label`` of its relay as the admin panel set it — ``relay`` by default; it is
followed by the flag/circle directly, with no ``_`` of its own):

* standalone key (link / QR / delivery outside a subscription):
  ``<label>_[<relay label>]<SERVER_FLAG_EMOJI>`` — e.g. ``xray_tcp_ab12c_🇫🇮``
  or, with the relay label ``🇷🇺➜``, ``xray_tcp_ab12c_🇷🇺➜🇫🇮``;
* member of a **basic** subscription: the same as a standalone key, except that a
  Hysteria2 member also ends with :data:`BASIC_ALT_SUFFIX` glued on after the
  flag with no separator — e.g. ``hy2_x7k2p_🇫🇮(alt.)`` or
  ``hy2_x7k2p_🇷🇺➜🇫🇮(alt.)`` — marking it as the alternative to VLESS TCP;
* member of an **extended** subscription: ``<label>_[<relay label>]<mark>``,
  where the mark is the preference circle of the member (no flag). A relay member
  gets the circle of its direct twin, because the circle is keyed by
  transport/profile.

This module deliberately imports nothing from ``bot`` or the per-protocol
services, so all of them — and the standalone subscription process — can use it
without an import cycle. The transport/profile resolution that the member name
needs lives here for the same reason; :class:`services.xray.XrayService`
delegates to it.
"""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from config.settings import Settings
from models.dto import VpnKey
from models.enums import KeyBundleKind, VpnKeyType
from services.key_templates import NameContext, Placeholder, name_problem, own_member, render_name
from services.key_types import NO_TYPES, KeyTypeCatalog, KeyTypes
from services.relay import RelaySnapshot, relay_marker

# XHTTP client transport profiles (see services.xray for what each one tunes).
# Defined here, re-exported by services.xray, so the naming code and the link
# builder share one list.
XHTTP_PROFILES: tuple[str, ...] = ("base", "multi", "antisib")
XHTTP_DEFAULT_PROFILE = "base"

# Preference circle per composition member, used only by the EXTENDED style: the
# colour ranks the average speed and latency the member gives, best (green) to
# worst (red), which is the order the subscription lists them in and the order
# the user should try them in. Keyed by the composition seam's member names
# (services.key_bundles.member_name / :func:`key_member_name`).
PREFERENCE_MARKS: dict[str, str] = {
    "xray_tcp": "🟢",
    "hysteria2": "🟢",
    "xray_http_base": "🟡",
    "xray_http_multi": "🟠",
    "xray_http_antisib": "🔴",
}

# Tail of a Hysteria2 member's name in a BASIC subscription. Both members of a
# basic subscription carry the same flag, so without it nothing in the client
# says which one to try first; hy2 is the alternative to VLESS TCP. Appended
# as is — no underscore, no space.
BASIC_ALT_SUFFIX = "(alt.)"


class NameStyle(StrEnum):
    """Which naming rule a rendered link follows."""

    # A key shown on its own: config screen, QR, create wizard, cached link.
    SINGLE = "single"
    # A member of a basic all-in-one subscription.
    BASIC = "basic"
    # A member of an extended all-in-one subscription.
    EXTENDED = "extended"


def bundle_name_style(kind: KeyBundleKind) -> NameStyle:
    """The naming rule the children of a bundle of *kind* are served with."""
    return NameStyle.BASIC if kind is KeyBundleKind.BASIC else NameStyle.EXTENDED


def normalize_transport(value: object) -> str:
    """Map any stored/requested transport to the canonical 'tcp' or 'http'."""
    return "http" if str(value or "").strip().lower() == "http" else "tcp"


def normalize_profile(value: object) -> str:
    """Map any stored/requested XHTTP profile to a known one (default base)."""
    profile = str(value or "").strip().lower()
    return profile if profile in XHTTP_PROFILES else XHTTP_DEFAULT_PROFILE


def key_transport(key: VpnKey) -> str:
    """A key's VLESS transport: the DB column, falling back to the payload."""
    return normalize_transport(getattr(key, "transport", None) or key.payload.get("transport"))


def key_profile(key: VpnKey) -> str:
    """A key's XHTTP profile: the column, then the payload, then the email prefix.

    The label fallback keeps a legacy row without the column on its real profile
    instead of silently reading as ``base``.
    """
    raw = getattr(key, "xhttp_profile", None) or key.payload.get("xhttp_profile")
    if raw:
        return normalize_profile(raw)
    label = str(getattr(key, "email_label", None) or key.payload.get("email_label") or "")
    for profile in XHTTP_PROFILES:
        if label.startswith(f"xray_http_{profile}_"):
            return profile
    return XHTTP_DEFAULT_PROFILE


def key_member_name(key: VpnKey) -> str:
    """The composition seam's member name of a provisioned key.

    ``xray_tcp`` / ``xray_http_<profile>`` / ``hysteria2``. A relay key has the
    same member name as its direct twin — relay is an attribute, not a member
    type — which is what gives the twin's circle to a relay member.
    """
    if key.key_type is VpnKeyType.XRAY:
        if key_transport(key) == "http":
            return f"xray_http_{key_profile(key)}"
        return "xray_tcp"
    return key.key_type.value


def key_slot_name(key: VpnKey) -> str:
    """What a subscription tells *key* from its other keys on the same server by: ``own:<code>``
    for a key of the admin's own type (services/key_types.py), else :func:`key_member_name`.

    :func:`key_member_name` stays the BASE — the protocol, the server's policy, the circle,
    ``{proto}``; a VLESS TCP key and one of an own type on VLESS TCP are two slots of one base.
    """
    return own_member(key.own_type) if key.own_type else key_member_name(key)


def key_label(key: VpnKey) -> str:
    """The stored label the display name starts from (never modified)."""
    if key.key_type is VpnKeyType.XRAY:
        return str(key.payload.get("email_label") or key.email_label or "")
    return str(key.email_label or key.payload.get("email_label") or "")


def key_display_name(key: VpnKey, style: NameStyle, settings: Settings, relays: RelaySnapshot) -> str:
    """THE display name of *key* in a link rendered with *style*.

    The relay marker is the ``label`` of the key's relay in *relays*; a key whose
    relay is deleted or unknown raises :class:`services.relay.RelayUnavailable`,
    exactly as rendering its host would a moment later.

    Returns ``""`` for a key with no label at all, so each link builder keeps
    its own historical fallback for that corrupt case.
    """
    label = key_label(key)
    if not label:
        return ""
    marker = relay_marker(relays, key.relay) if key.relay else None
    return style_display_name(label, key_member_name(key), marker, style, settings.server_flag_emoji)


def style_display_name(label: str, member: str, marker: str | None, style: NameStyle, flag: str) -> str:
    """The rule of :func:`key_display_name` on plain values — *marker* is the relay's
    marker, None for a key on the main server. The template editor's preview of a
    member named «по стилю» uses it, so the preview is the name a key really gets."""
    if style is NameStyle.EXTENDED:
        tail = PREFERENCE_MARKS.get(member, "")
    else:
        tail = flag
        if style is NameStyle.BASIC and member == "hysteria2":
            tail += BASIC_ALT_SUFFIX
    if marker is not None:
        # No "_" between the relay's marker and the flag/circle: the admin writes
        # a separator into the marker when they want one (``🇷🇺➜``, ``ru_``).
        return f"{label}_{marker}{tail}"
    return f"{label}_{tail}" if tail else label


def templated_display_name(
    key: VpnKey,
    text: str | None,
    style: NameStyle,
    settings: Settings,
    relays: RelaySnapshot,
    placeholders: Sequence[Placeholder] = (),
    *,
    n: int | None = None,
    types: KeyTypes = NO_TYPES,
) -> str:
    """The display name of *key* by the name template *text* (services/key_templates.py), for a
    key of the admin's own type else by that of the type in *types*.

    ``None`` — a member with no name template of its own, as every member of the two
    factory compositions — is :func:`key_display_name` with *style*, byte for byte. So is a template
    whose rendered name cannot be a ``#fragment`` (empty, too long — say a relay's label
    grew after the template was saved): a key is always served, under the kind's name.
    """
    own = types.get(key.own_type)
    if text is None and own is not None:
        text = own.name_template
    if text is None:
        return key_display_name(key, style, settings, relays)
    member = key_member_name(key)
    ctx = NameContext(
        member=member,
        label=key_label(key),
        # A row read before v49 has none: the label's own random tail, stable as well.
        rand=key.name_rand or key_label(key).rsplit("_", 1)[-1],
        relay=key.relay,
        relay_marker=relay_marker(relays, key.relay) if key.relay else "",
        flag=settings.server_flag_emoji,
        mark=PREFERENCE_MARKS.get(member, ""),
        n=n,
        type=own.name if own is not None else "",
    )
    name = render_name(text, ctx, placeholders)
    return name if name_problem(name) is None else key_display_name(key, style, settings, relays)


class SingleNames:
    """The single keys' name templates (docs/key-templates.md), as the bot last loaded them.

    A bounded holder (one name per member, the admin's placeholders), filled by
    services/key_templates_admin.KeyTemplateService at start and after every change, and
    read by the two places that name a single key's link: XrayService.key_link and
    HysteriaService's link. Empty — the default — names every single key as before. *types*: the
    admin's own key types, each of which has the name template of its keys on itself.
    """

    def __init__(self, types: KeyTypeCatalog | None = None) -> None:
        self.types = types if types is not None else KeyTypeCatalog()
        self.names: dict[str, str] = {}
        self.placeholders: tuple[Placeholder, ...] = ()

    def load(self, names: dict[str, str], placeholders: Sequence[Placeholder]) -> None:
        self.names = {member: text for member, text in names.items() if text}
        self.placeholders = tuple(placeholders)

    def name(self, key: VpnKey, settings: Settings, relays: RelaySnapshot) -> str:
        """*key*'s single-key display name: its member's template, else today's."""
        types = self.types.snapshot
        text = self.names.get(key_member_name(key)) if types.get(key.own_type) is None else None
        return templated_display_name(key, text, NameStyle.SINGLE, settings, relays, self.placeholders, types=types)
