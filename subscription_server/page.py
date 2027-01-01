"""The page a browser gets at the address of a subscription (docs/subscription.md, «The page for a browser»).

What the subscription is called, whether it works and why not, how much traffic is used and till when it lasts, buttons
that add it to an app, and its address as a QR code and as text. A link of a single key is not there: a browser sends no
HWID, so with them the page would be a way around the device limit (docs/devices.md).

One document that loads nothing and runs nothing, and ``Content-Security-Policy`` keeps it that way. Everything from the
database is escaped.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from itertools import groupby
from urllib.parse import quote

from config.settings import Settings
from i18n import resolve_locale, t, use_locale
from services.access_view import in_period, quota_text, stop_sentence, term_text
from services.devices import limit_of
from subscription_server.render import SubscriptionRenderError, render_keys, stop_now
from subscription_server.store import BundleView
from utils.formatting import format_traffic
from utils.qr import qr_matrix


@dataclass(frozen=True, slots=True)
class _App:
    name: str
    # What opens the app and adds the subscription. {url}: its address, {quoted}: the same as a part of a query.
    link: str
    # It says which device it is on, so a subscription with a device limit works in it.
    hwid: bool = False


_APPS: tuple[_App, ...] = (
    _App("Happ", "happ://add/{url}", hwid=True),
    _App("INCY", "incy://add/{url}", hwid=True),
    _App("v2RayTun", "v2raytun://import/{url}", hwid=True),
    _App("Streisand", "streisand://import/{url}"),
    _App("Hiddify", "hiddify://import/{url}"),
    _App("Stash", "stash://install-config?url={quoted}"),
    _App("Clash", "clash://install-config?url={quoted}"),
    _App("sing-box", "sing-box://import-remote-profile?url={quoted}#{name}"),
)

_STYLE = """
:root{color-scheme:light dark;--back:#f1f3f6;--card:#fff;--line:#d9dee5;--text:#1b1f24;--soft:#5c6672;--link:#1d5fd1}
@media(prefers-color-scheme:dark){:root{--back:#0f1216;--card:#1a1e24;--line:#323943;--text:#e7eaee;--soft:#9ba5b2;--link:#82adff}}
*{box-sizing:border-box}
body{margin:0;padding:1rem;background:var(--back);color:var(--text);font:1rem/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:28rem;margin:0 auto}
section{margin:0 0 1rem;padding:1.1rem;background:var(--card);border:1px solid var(--line);border-radius:1rem}
h1{margin:0 0 .35rem;font-size:1.35rem;overflow-wrap:anywhere}
h2{margin:0 0 .35rem;font-size:1.05rem}
p{margin:.35rem 0}
dl{display:grid;grid-template-columns:auto 1fr;gap:.35rem 1rem;margin:.9rem 0 0}
dt{color:var(--soft)}
dd{margin:0}
a{color:var(--link)}
.say{white-space:pre-line;overflow-wrap:anywhere}
.soft{color:var(--soft)}
.apps{display:grid;grid-template-columns:repeat(auto-fill,minmax(7.5rem,1fr));gap:.5rem;margin-top:.8rem}
.apps a{padding:.65rem .5rem;border:1px solid var(--line);border-radius:.7rem;text-align:center;text-decoration:none;font-weight:600}
svg{display:block;width:100%;max-width:17rem;height:auto;margin:.9rem auto;border-radius:.6rem}
code{display:block;padding:.65rem;border:1px solid var(--line);border-radius:.7rem;font-size:.85rem;overflow-wrap:anywhere;user-select:all;-webkit-user-select:all}
"""

# Nothing may be loaded, run, sent or framed; the one style is known by its hash.
_POLICY = (f"default-src 'none'; style-src 'sha256-{base64.b64encode(hashlib.sha256(_STYLE.encode('utf-8')).digest()).decode('ascii')}'; "
           "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HEADERS: Mapping[str, str] = {
    "Content-Security-Policy": _POLICY,
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
}


def is_browser(headers: Mapping[str, str]) -> bool:
    """A browser asks for ``text/html``. So does Java's own HTTP client, which an app may be made with; but only
    a browser calls itself ``Mozilla/…``."""
    return "text/html" in headers.get("Accept", "").lower() and headers.get("User-Agent", "").startswith("Mozilla/")


def render_page(view: BundleView, settings: Settings, address: str, *, clock: Callable[[], float]) -> str:
    """The document, in the language of the subscription's owner. *address*: the subscription's own.

    Raises :class:`SubscriptionRenderError` for a subscription that gives an app nothing either."""
    now = datetime.fromtimestamp(clock(), UTC)
    stop = stop_now(view, now)
    if stop is None and not render_keys(view, settings, clock=clock):
        raise SubscriptionRenderError(f"bundle {view.bundle.id} has no active children")
    with use_locale(view.language):
        facts = [(t("page_traffic"), _traffic(view, now)), (t("page_term"), term_text([view.expires_at], now))]
        name = escape(view.bundle.label)
        parts = [
            f"<section><h1>{name}</h1>",
            f"<p>{escape(stop_sentence(stop, now) if stop is not None else t('page_works'))}</p>",
            f'<p class="say">📣 {escape(view.info.announce)}</p>' if view.info.announce else "",
            "<dl>", *(f"<dt>{escape(what)}</dt><dd>{escape(said)}</dd>" for what, said in facts if said), "</dl>",
            f'<p><a href="{escape(view.info.support)}">{escape(t("page_support"))}</a></p>' if view.info.support else "",
            f'</section>\n<section><h2>{escape(t("page_add"))}</h2><p class="soft">{escape(t("page_add_hint"))}</p>',
            f'<nav class="apps">{_buttons(view, settings, address)}</nav>',
            f'</section>\n<section><h2>{escape(t("page_other"))}</h2><p class="soft">{escape(t("page_other_hint"))}</p>',
            _qr(address, t("page_qr")),
            f"<code>{escape(address)}</code></section>",
        ]
        return (f'<!DOCTYPE html>\n<html lang="{resolve_locale()}"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow">'
                f"<title>{name}</title><style>{_STYLE}</style></head>\n<body><main>{''.join(parts)}</main></body></html>\n")


def _traffic(view: BundleView, now: datetime) -> str | None:
    """The same number the bot and the apps show: of the quota's period, or of all time."""
    quota = quota_text(in_period(view.limits, now), now)
    if quota is not None or view.traffic is None:
        return quota
    return t("page_traffic_all", used=format_traffic(view.traffic.total_bytes))


def _buttons(view: BundleView, settings: Settings, address: str) -> str:
    """With a device limit an app that does not say its device would only be told so: it has no button then."""
    limited = bool(limit_of(view.limits, settings))
    words = {"url": address, "quoted": quote(address, safe=""), "name": quote(view.bundle.label, safe="")}
    return "".join(f'<a href="{escape(app.link.format_map(words))}">{escape(app.name)}</a>' for app in _APPS if app.hwid or not limited)


def _qr(address: str, label: str) -> str:
    """Black on white in a dark theme as well: a camera reads no other way."""
    modules = qr_matrix(address)
    size = len(modules)
    path = "".join(f"M{x} {y}h{length}v1h-{length}z" for y, row in enumerate(modules) for x, length in _dark(row))
    return (f'<svg viewBox="0 0 {size} {size}" role="img" aria-label="{escape(label)}" shape-rendering="crispEdges">'
            f'<path fill="#fff" d="M0 0h{size}v{size}h-{size}z"/><path fill="#000" d="{path}"/></svg>')


def _dark(row: Sequence[bool | None]) -> Iterator[tuple[int, int]]:
    """(where it begins, how long it is) of every run of dark modules."""
    at = 0
    for dark, run in groupby(row, bool):
        length = len(list(run))
        if dark:
            yield at, length
        at += length
