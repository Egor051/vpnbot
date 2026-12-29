"""What the bot and the page of the template editor say to each other (docs/miniapp.md).

THERE — in the ``#fragment`` of the page's address, which a browser never sends to the hosting: the
template, the names and labels of the relays, the placeholders, the names of the admin's own key types.
Nothing else: no key, no address of a server, no setting of a type, nobody's name. ``t=`` is base64url of raw DEFLATE of compact JSON; Telegram adds its own
parameters behind it.

BACK — ``Telegram.WebApp.sendData``: the document of «📝 Редактировать текстом», read by the same
reader (services/template_document.py) and checked by the same checks. Its first line is a comment
with the template's id, for a bot that was restarted meanwhile.

``miniapp/tests/samples.json`` is what both sides must agree on: tests/test_miniapp_state.py and
miniapp/tests/core.test.mjs read it.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import zlib
from collections.abc import Sequence
from typing import Any

from services.key_templates import BundleTemplate, Placeholder
from services.key_types import NO_TYPES, KeyTypes
from services.relay import RelaySnapshot
from services.template_document import template_version
from services.template_text import template_title

# What a page and a bot must both know; a page says which ones it does (miniapp/miniapp.json).
# 2: the order of the keys and the routes for all the servers and for a list of them; 3: the key
# types of the admin's own. The page speaks the earlier ones as well: it is published before the bots
# are updated.
PROTOCOL = 3
# Telegram's limit of sendData.
SEND_MAX_BYTES = 4096
# An address longer than this is not tried: the text and the file stay.
URL_MAX = 4096
_ID_RE = re.compile(r"\A\s*#\s*id:\s*(\d{1,9})\s*(?:\n|\Z)")
_ADDRESS_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}|[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}", re.IGNORECASE)


def _no_address(value: str) -> str:
    """*value*, or nothing when an IP address was written into it: the page needs no address."""
    for found in _ADDRESS_RE.findall(value):
        try:
            ipaddress.ip_address(found)
        except ValueError:
            continue
        return ""
    return value


def page_state(
    template: BundleTemplate, relays: RelaySnapshot, placeholders: Sequence[Placeholder], *, flag: str, language: str,
    types: KeyTypes = NO_TYPES, version: str | None = None, needs_members: bool = False,
) -> dict[str, Any]:
    """The template as the page reads it (core.js ``stateOf``). *version*: of the stored template when
    *template* is a draft over it."""
    served = {relay.name for relay in relays.for_subscriptions}
    return {
        "p": PROTOCOL, "l": language, "i": template.id,
        "v": version if version is not None else template_version(template) if template.id else "",
        "n": template_title(template), "k": template.kind, "a": template.visibility, "o": template.order,
        "d": template.description, "e": template.description_en,
        "m": [[m.member, m.route, m.name or ""] for m in template.members],
        "r": [[relay.name, _no_address(relay.label), relay.location or "", int(relay.name in served)] for relay in relays.relays],
        "f": flag,
        "h": [[ph.name, _no_address(ph.value), {server: _no_address(value) for server, value in ph.per_server.items()}]
              for ph in placeholders],
        "t": [[own.code, own.name, own.base, own.name_template or ""] for own in types.items],
        "u": int(needs_members or template.is_default),
    }


def page_url(address: str, state: dict[str, Any]) -> str:
    """The address the button opens."""
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = packer.compress(json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode()) + packer.flush()
    return f"{address}#t={base64.urlsafe_b64encode(packed).decode().rstrip('=')}"


def template_of(text: str) -> int | None:
    """Which template the text that came back names; 0 is a new one, None — it says nothing."""
    found = _ID_RE.match(text)
    return int(found[1]) if found is not None else None
