
import base64
import logging
import time
from urllib.parse import quote
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timezone

from bot.formatters import hysteria2_key_link
from config.settings import Settings
from i18n import use_locale
from models.dto import VpnKey
from models.enums import VpnKeyType
from repositories.devices import Places
from services.access_view import Stop, in_period, joint, stop_of, stop_sentence
from services.devices import NoHwid, refusal_sentence
from services.geo_serving import Serving, base_url, dressed
from services.key_bundles import child_slot, served_children, template_order
from services.key_naming import (
    NameStyle,
    bundle_name_style,
    key_display_name,
    key_member_name,
    templated_display_name,
)
from services.key_types import NO_TYPES, KeyTypeCatalog, KeyTypes
from services.relay import RelayCatalog, RelaySnapshot
from services.xray import XrayService
from services.routing_profiles import (
    DEFAULT_ROUTING,
    HAPP,
    INCY,
    RoutingChoice,
    check,
    client_of,
    header_value,
    off_value,
    saying_off,
)
from subscription_server.hosts import request_host
from subscription_server.store import BundleView
from utils.dns_names import covers

logger = logging.getLogger(__name__)

# The one entry of an answer without servers: its name says why there are none. All the keys are suspended
# (docs/access-limits.md), or the device gets none (docs/devices.md).
# 192.0.2.1 is of the documentation range, so it exists nowhere. Not 0.0.0.0 or 127.0.0.1: on a phone a
# local proxy may listen there.
REASON_LINK = "vless://00000000-0000-0000-0000-000000000000@192.0.2.1:1?encryption=none&security=none&type=tcp#"
# In hours: the app asks again this soon, so the servers are back in it soon as well.
STOPPED_UPDATE_INTERVAL_HOURS = "1"

# The display name of each child is built by services.key_naming.key_display_name
# — the same function the bot's per-key screen uses — with the bundle's naming
# rule: an EXTENDED bundle appends the preference circle (🟢 🟡 🟠 🔴, the order to
# try the profiles in), a BASIC bundle names its members like standalone keys
# (``<label>_[<relay label>]<SERVER_FLAG_EMOJI>``, with ``(alt.)`` glued onto the
# Hysteria2 member's name). The circles are confined to extended subscriptions,
# where there is something to rank against.


class SubscriptionRenderError(RuntimeError):
    """A child key could not be rendered into a client link.

    Always fatal for the whole response: a subscription that silently drops the
    protocol whose row was malformed would leave the user with a working-looking
    profile that is missing exactly the transport they needed. The endpoint
    answers 404 instead, so the client keeps the profile it already has.
    """


class _VlessLinkRenderer(XrayService):
    """Reuse of the single source of truth for the ``vless://`` link format.

    ``XrayService._build_vless_link`` is what the per-key path renders, and a
    subscription link that differs from it — by one REALITY parameter, one xhttp
    ``extra`` field, one missing ``spx`` — is a key that connects from the bot's
    message and fails from the sub-URL. So this subclass calls that method rather
    than restating the format.

    It deliberately initialises ONLY ``settings``, the relays snapshot of this
    request (the host and the marker of a relay child), the admin's own key types
    of this request (their settings) and the wall clock the spiderX rotation of bundle children
    reads: the mutation-capable half of the service — repositories, config
    adapters, the audit writer — is left unset, so this object physically cannot
    apply anything to a backend. Any future dependency added to the link builder
    surfaces as an AttributeError, which the endpoint turns into a fail-closed
    404, and is pinned by the drift test that compares this output against a
    fully-constructed XrayService.
    """

    def __init__(
        self,
        settings: Settings,
        unix_clock: Callable[[], float] = time.time,
        relays: RelaySnapshot | None = None,
        types: KeyTypes = NO_TYPES,
    ) -> None:
        self.settings = settings
        self.unix_clock = unix_clock
        self.types = KeyTypeCatalog(types)
        self.relays = RelayCatalog(relays) if relays is not None else RelayCatalog()

    def member_name(self, key: VpnKey) -> str:
        """The composition seam's name for a provisioned Xray child.

        Resolved through the shared transport/profile lookups (column → payload →
        email label), so a legacy row without the columns still lands on the right
        member instead of silently ranking as ``base``.
        """
        return key_member_name(key)

    def vless_link(
        self, key: VpnKey, *, now_unix: int, style: NameStyle = NameStyle.EXTENDED, name: str | None = None
    ) -> str:
        """Render one Xray child exactly as the single-key config view does.

        This path is where "this key is a bundle member" is KNOWN rather than
        guessed — every key reaching it is a child of the bundle being served — so
        it states that to the spiderX seam explicitly. With rotation off the seam
        returns the stored value and the link is the per-key link, byte for byte,
        apart from the display name, which follows the bundle's naming *style*.
        The host follows the child's relay (its relay's ``host`` for a relay child).
        """
        uuid_value = str(key.payload.get("uuid") or key.uuid or "")
        short_id = str(key.payload.get("short_id") or key.public_payload.get("short_id") or "")
        email_label = str(key.payload.get("email_label") or key.email_label or "")
        if not uuid_value or not email_label:
            raise SubscriptionRenderError(f"Xray key {key.id} has no uuid/email_label")
        fingerprint = str(key.payload.get("fingerprint")) if key.payload.get("fingerprint") else None
        return self._build_vless_link(
            uuid_value,
            short_id,
            name if name is not None else key_display_name(key, style, self.settings, self.relays.snapshot),
            fingerprint=fingerprint,
            transport=self._key_transport(key),
            profile=self._key_profile(key),
            spider_x=self.link_spider_x(key, bundle_member=True, now_unix=now_unix),
            relay=key.relay,
            # Z03 (audit Z03-015): the key's own flow, as on its per-key link.
            flow=self._key_flow(key),
            own_type=key.own_type,
        )


@dataclass(frozen=True, slots=True)
class RenderedSubscription:
    """The response body (base64) plus the subscription headers that go with it."""

    body: str
    headers: dict[str, str]
    # How many links the body holds — what the endpoint logs as served (a relay
    # child skipped or a server its policy leaves out is not one of them).
    link_count: int = 0
    # Why the subscription is stopped; None: it is not.
    stop: Stop | None = None


def render_links(
    view: BundleView, settings: Settings, *, clock: Callable[[], float] = time.time
) -> tuple[str, ...]:
    """Render every active child of the bundle into its client link.

    Order comes from the composition seam (:func:`services.key_bundles.subscription_sort_key`),
    NOT from the children's ``id`` order: every direct child first, then the
    children of relay #1, relay #2, … in relay order (``relays.id``), each group
    in the composition order. A bundle provisioned before the seam's order last
    changed would otherwise keep serving the old one, and the preference marks
    only read as a ranking when the list is actually sorted by it. Anything the
    seam does not know keeps its relative position at the end of its group.

    The bundle's kind picks the naming rule (:func:`services.key_naming.bundle_name_style`).
    Hosts and relay markers come from ``view.relays`` — the ``relays`` table as
    read for this very request.

    A child whose relay is switched off, deleted or unknown is SKIPPED with a
    warning — the rest of the subscription is still served. That is the one
    deliberate exception to "a child that cannot render fails the whole
    response": switching a relay off is an operator decision, not a corrupt
    row, and must not take the direct links of every relay-carrying bundle down
    with it. Rendering such a child would need a host the bot refuses to invent.

    A protocol that cannot ride a v2ray subscription never reaches here (AWG and
    the proxies are excluded from ``bundle_composition``), so anything else is a
    corrupt row and fails the whole render rather than being skipped.

    A child the policy of its server does not serve (docs/servers.md) is left out too,
    failing open when that would leave nothing.

    WHICH children are served is :func:`services.key_bundles.served_children` — the
    very function the bundle's card lists «Состав» with, so the two cannot disagree.

    *clock* is read ONCE per response: every child is rendered at the same instant,
    which only matters to the rotating spiderX (XRAY_SPIDER_X_ROTATION_HOURS).
    """
    relays = view.relays
    renderer = _VlessLinkRenderer(settings, clock, relays, view.types)
    now_unix = renderer.link_instant()
    style = bundle_name_style(view.bundle.kind)
    served = served_children(view.bundle.template_id, view.keys, relays)
    for key in served.relay_off:
        logger.warning(
            "subscription: bundle_id=%s skipping child key_id=%s — relay %r is switched off or deleted",
            view.bundle.id,
            key.id,
            key.relay,
        )
    if served.fail_open:
        # The hidden children stay provisioned, in Xray and in the database, so the
        # switch is instant and reversible; showing a server the admin meant to hide
        # is the lesser harm than an empty subscription (a 404, nothing for the client).
        logger.warning(
            "subscription: bundle_id=%s — the servers' policies leave nothing of this subscription; "
            "serving it unfiltered (fail-open)",
            view.bundle.id,
        )
    keys, names = _template_order(view, served.keys)
    links: list[str] = []
    for n, key in enumerate(keys, start=1):
        name = templated_display_name(key, names.get(child_slot(key)), style, settings, relays,
                                      view.placeholders, n=n, types=view.types)
        if key.key_type is VpnKeyType.XRAY:
            links.append(renderer.vless_link(key, now_unix=now_unix, style=style, name=name))
        elif key.key_type is VpnKeyType.HYSTERIA2:
            links.append(_hysteria2_link(key, settings, relays, style, name))
        else:
            raise SubscriptionRenderError(
                f"key {key.id} of type {key.key_type.value} cannot ride a subscription"
            )
    return tuple(links)


def _template_order(
    view: BundleView, keys: tuple[VpnKey, ...]
) -> tuple[tuple[VpnKey, ...], dict[tuple[str, str | None], str | None]]:
    """*keys* in the order of the bundle's template, and {their slot: name template}.

    No template (a view built by hand): the served order and no names. Otherwise
    services/key_bundles.template_order, which keeps the old order of an unchanged factory one.
    """
    if view.template is None:
        return keys, {}
    return template_order(view.template, keys, view.relays)


def _hysteria2_link(
    key: VpnKey, settings: Settings, relays: RelaySnapshot, style: NameStyle, name: str | None = None
) -> str:
    secret = str(key.payload.get("secret") or "")
    label = key.email_label or ""
    if not secret or not label:
        raise SubscriptionRenderError(f"Hysteria2 key {key.id} has no secret/label")
    return hysteria2_key_link(key, settings, relays, style=style, name=name)


def render_subscription(
    view: BundleView, settings: Settings, *, clock: Callable[[], float] = time.time, user_agent: str | None = None,
    host: str | None = None, serving: Serving | None = None, refusal: Places | NoHwid | None = None,
) -> RenderedSubscription:
    """Build the full base64 subscription body and its headers.

    *user_agent*: which app asks — the ``routing`` header is written for it (:func:`routing_header`).
    *host*: the one the request came to; *serving*: the geo files given here (docs/geo-files.md).

    A subscription whose keys are all suspended has one entry instead of links: it says why, and an
    ``announce`` header says the same. A ``404`` would leave the app with servers that do not work.
    *refusal*: why the device that asks gets no servers (docs/devices.md); it is told the same way.

    Raises :class:`SubscriptionRenderError` when the bundle has nothing to serve
    or any child fails to render — the caller must translate that into a 404 with
    an empty body, never a partial config and never a 500.
    """
    now = datetime.fromtimestamp(clock(), UTC)
    headers = _headers(view, settings, now)
    stop = joint([stop_of(key, view.bundle, view.limits, now) for key in view.stopped])
    reason = None
    with use_locale(view.language):
        if stop is not None:
            reason = stop_sentence(stop, now)
        elif refusal is not None:
            reason = refusal_sentence(refusal)
            headers["x-hwid-active"] = "true"
    links: tuple[str, ...] = ()
    if reason is None:
        links = render_links(view, settings, clock=clock)
        if not links:
            raise SubscriptionRenderError(f"bundle {view.bundle.id} has no active children")
        body = "\n".join(links)
    else:
        body = REASON_LINK + quote(reason, safe="")
        headers["announce"] = _base64_value(reason)
        headers["Profile-Update-Interval"] = STOPPED_UPDATE_INTERVAL_HOURS
    routing = routing_header(view, settings, user_agent, now=int(clock()), host=host, serving=serving)
    if routing is not None:
        headers["routing"] = routing
    return RenderedSubscription(
        body=base64.b64encode(body.encode("utf-8")).decode("ascii"), headers=headers, link_count=len(links), stop=stop)


def geo_host(view: BundleView, settings: Settings, asked: str | None) -> str:
    """The host the geo files are named at: the one the client came to with *asked* (it reaches that
    one), but only when it is a name of ours the certificate covers. Anything else in the request:
    the subscription's own host."""
    name = request_host(asked)
    ours = {view.backup_host, *(relay.host for relay in view.relays.enabled)}
    if name is not None and view.cert_names is not None and name in ours and covers(view.cert_names, name):
        return name
    return (settings.hysteria2_sni or settings.hysteria2_host).strip()


def routing_header(
    view: BundleView, settings: Settings, user_agent: str | None, *, now: int, host: str | None = None, serving: Serving | None = None,
) -> str | None:
    """What the ``routing`` header says to the app that asks (docs/routing.md); None: no header.

    None while the admin has never switched the rules on, for an app the bot does not know, and —
    with a WARNING — for a profile that cannot be sent: whatever is wrong with the rules, the
    person's keys are served.
    """
    if view.routing is None:
        return None
    try:
        client = client_of(user_agent)
        if client is None:
            return None
        template = view.template.routing if view.template is not None else DEFAULT_ROUTING
        own = RoutingChoice(none=view.bundle.routing_none, stopped_at=view.bundle.routing_stopped_at)
        if not view.routing.settings.on or template.none or own.none:
            period = settings.subscription_update_interval_hours * 3600
            created = int(datetime.fromisoformat(view.bundle.created_at).timestamp())
            off = saying_off(view.routing.settings, template, own, created=created, now=now, period=period)
            return off_value(client) if off else None
        profile = view.routing.profile
        if profile is None:
            logger.warning("subscription: bundle_id=%s — its routing profile is gone, no rules are sent", view.bundle.id)
            return None
        problems = check(profile.data)
        if problems:
            raise problems[0].error
        if client in (HAPP, INCY):  # v2rayTun's format has no addresses of geo files
            name, port = geo_host(view, settings, host), settings.subscription_public_port
            base = base_url(name, port, serving.secret) if serving is not None and name and port > 0 else None
            profile = replace(profile, data=dressed(profile.data, serving, base))
        return header_value(client, profile, v2raytun=view.routing.settings.v2raytun)
    except Exception as exc:
        logger.warning("subscription: bundle_id=%s — the routing rules cannot be sent, served without them: %s", view.bundle.id, exc)
        return None


def _headers(view: BundleView, settings: Settings, now: datetime) -> dict[str, str]:
    headers = {
        "Profile-Title": _profile_title(view.bundle.label),
        "Profile-Update-Interval": str(settings.subscription_update_interval_hours),
    }
    userinfo = _subscription_userinfo(view, now)
    if userinfo:
        headers["Subscription-Userinfo"] = userinfo
    fallback = fallback_url(view, settings)
    if fallback:
        headers["fallback-url"] = fallback
    return headers


def fallback_url(view: BundleView, settings: Settings) -> str | None:
    """The subscription's second update URL, or None.

    ``https://<internal relay's name>:<SUBSCRIPTION_PUBLIC_PORT>/sub/<token>`` while the
    admin has «резервный адрес подписки» on (docs/failover.md) — reachable from Russia
    whatever is blocked abroad. Else ``https://<spare server's host>:…/sub/<token>``, only
    when the admin switched «fallback-url в подписке» on (off by default): the first external
    relay (services.relay.spare_order) whose name the certificate covers. Always only with a
    public port.

    Happ reads this header only for a subscription with a Provider ID, so the bot also
    shows the second URL on the subscription's card; the failover's real mechanism is
    the DNS switch (docs/relay.md). The relay forwards the subscription port to this
    server, so the URL reaches the very same endpoint; its certificate must cover the name —
    the bot gives no other backup host, and a spare outside the certificate gives no header.
    """
    if settings.subscription_public_port <= 0:
        return None
    host = view.backup_host
    if not host:
        spares = view.relays.spares if view.fallback_url else ()
        host = next((r.host for r in spares if view.cert_names is None or covers(view.cert_names, r.host)), "")
    if not host:
        return None
    netloc = host if settings.subscription_public_port == 443 else f"{host}:{settings.subscription_public_port}"
    return f"https://{netloc}/sub/{quote(view.bundle.token, safe='')}"


def _profile_title(label: str) -> str:
    """The bundle's own display label, base64-wrapped only if it is not ASCII.

    ``base64:``-prefixed titles are the client-side convention for non-ASCII
    names; bot-generated labels (``bundle_XXXXX``) never need it, but a
    hand-edited label must not break the header encoding.
    """
    return label if label.isascii() and label.isprintable() else _base64_value(label)


def _base64_value(text: str) -> str:
    """*text* in a header, in any language: the client apps know the prefix."""
    return "base64:" + base64.b64encode(text.encode("utf-8")).decode("ascii")


def _subscription_userinfo(view: BundleView, now: datetime) -> str:
    """Build ``Subscription-Userinfo`` from values that actually exist.

    Emitted only when measured: ``upload``/``download`` are the owner's traffic of
    all time, from the same query (:mod:`repositories.traffic_scope`) as «Трафик за
    всё время» in the personal cabinet, on the user card and on the subscription's
    screen, so the figure a VPN client shows and the figure the bot shows are one
    number. Deleted keys are included: a counter in a client app is read as "what
    this account has used", and without them deleting a key made that counter go
    backwards. Omitted entirely when nothing
    has ever been measured for that owner. ``expire`` comes from the children's
    shared expiry.

    An owner with a traffic quota (docs/access-limits.md) gets the count of its
    current period and ``total``, the quota: what is left is what the app shows.
    Without a quota ``total`` is NEVER emitted: any number there would be
    invented, and clients read it as a hard limit.
    """
    parts: list[str] = []
    limits = in_period(view.limits, now)
    if limits is not None and limits.quota_bytes is not None:
        parts += [f"upload={limits.used_up_bytes}", f"download={limits.used_down_bytes}", f"total={limits.quota_bytes}"]
    elif view.traffic is not None:
        parts.append(f"upload={view.traffic.uploaded_bytes}")
        parts.append(f"download={view.traffic.downloaded_bytes}")
    expire = _expire_timestamp(view.expires_at)
    if expire is not None:
        parts.append(f"expire={expire}")
    return "; ".join(parts)


def _expire_timestamp(expires_at: str | None) -> int | None:
    """Convert the stored ISO expiry into the unix seconds clients expect.

    Naive timestamps are read as UTC (the clock provider writes UTC). An
    unparseable value yields None — the header simply omits ``expire`` rather
    than advertising a wrong expiry date.
    """
    if not expires_at:
        return None
    try:
        parsed = datetime.fromisoformat(expires_at)
    except ValueError:
        logger.warning("subscription: unparseable expires_at on a bundle child — omitting expire")
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())
