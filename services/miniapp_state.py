"""What the bot and the page of the editor say to each other (docs/miniapp.md).

THERE — in the ``#fragment`` of the page's address, which a browser never sends to the hosting: the
template with the names of the admin's own key types, or one such type with its settings and what the
server takes of them; and for the names in the client the names and labels of the relays and the
placeholders. Nothing else: no key, no address of a server, nobody's name. ``t=`` is base64url of raw
DEFLATE of compact JSON; Telegram adds its own parameters behind it.

BACK — ``Telegram.WebApp.sendData``: the document of «📝 Редактировать текстом», read by the same
reader (services/template_document.py, services/key_type_document.py) and checked by the same checks.
Its first line is a comment with the template's id or the type's code, for a bot that was restarted
meanwhile.

``miniapp/tests/samples.json`` is what both sides must agree on: tests/test_miniapp_state.py and
tests/test_miniapp_types.py read it, and the page's own tests (miniapp/tests/).
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import zlib
from collections.abc import Mapping, Sequence
from typing import Any

from services.key_templates import MEMBERS, OWN_CODE_MAX, BundleTemplate, Placeholder
from services.key_types import NEW_CODE, NO_TYPES, KeyTypes, OwnType, ServerLimits, Settings, type_version
from services.relay import RelaySnapshot
from services.template_document import template_version
from services.template_text import template_title

# What a page and a bot must both know; a page says which ones it does (miniapp/miniapp.json).
# 2: the order of the keys and the routes for all the servers and for a list of them; 3: the key
# types of the admin's own; 4: the form of such a type. The page speaks the earlier ones as well: it is
# published before the bots are updated.
PROTOCOL = 4
# Telegram's limit of sendData.
SEND_MAX_BYTES = 4096
# An address longer than this is not tried: the text and the file stay.
URL_MAX = 4096
_ID_RE = re.compile(r"\A\s*#\s*id:\s*(\d{1,9})\s*(?:\n|\Z)")
_TYPE_RE = re.compile(rf"\A\s*#\s*type:\s*([a-z0-9][a-z0-9-]{{0,{OWN_CODE_MAX - 1}}})\s*(?:\n|\Z)")
_VERSION_RE = re.compile(r"^version: \S", re.MULTILINE)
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


def _surroundings(relays: RelaySnapshot, placeholders: Sequence[Placeholder], flag: str, language: str) -> dict[str, Any]:
    """What every form of the page has: who reads it, and what a name in the client is filled in with."""
    served = {relay.name for relay in relays.for_subscriptions}
    return {
        "p": PROTOCOL, "l": language,
        "r": [[relay.name, _no_address(relay.label), relay.location or "", int(relay.name in served)] for relay in relays.relays],
        "f": flag,
        "h": [[ph.name, _no_address(ph.value), {server: _no_address(value) for server, value in ph.per_server.items()}]
              for ph in placeholders],
    }


def page_state(
    template: BundleTemplate, relays: RelaySnapshot, placeholders: Sequence[Placeholder], *, flag: str, language: str,
    types: KeyTypes = NO_TYPES, version: str | None = None, needs_members: bool = False,
) -> dict[str, Any]:
    """The template as the page reads it (core.js ``stateOf``). *version*: of the stored template when
    *template* is a draft over it."""
    return {
        **_surroundings(relays, placeholders, flag, language), "i": template.id,
        "v": version if version is not None else template_version(template) if template.id else "",
        "n": template_title(template), "k": template.kind, "a": template.visibility, "o": template.order,
        "d": template.description, "e": template.description_en,
        "m": [[m.member, m.route, m.name or ""] for m in template.members],
        "t": [[own.code, own.name, own.base, own.name_template or ""] for own in types.items],
        "u": int(needs_members or template.is_default),
    }


def type_state(
    own: OwnType, relays: RelaySnapshot, placeholders: Sequence[Placeholder], *, flag: str, language: str, types: KeyTypes,
    limits: ServerLimits, usual_mode: str, usual: Mapping[str, Settings], version: str | None = None,
) -> dict[str, Any]:
    """A key type of the admin's own as the page reads it (keytype.js ``typeStateOf``); one without a code
    is new. *version*: of the stored type when *own* is a draft over it. *usual_mode*: the mode of a type
    that names none; *usual*: what a new type starts from, by its base. What the server decides is not
    here: the page has the names of those fields itself, their values are nobody's but the bot's."""
    return {
        **_surroundings(relays, placeholders, flag, language), "w": "type",
        "c": own.code, "v": version if version is not None else type_version(own) if own.code else "",
        "n": own.name, "b": own.base, "a": own.visibility, "x": own.name_template or "", "s": dict(own.settings),
        "z": [list(limits.modes), limits.post_bytes, *limits.padding], "y": usual_mode,
        "g": {base: dict(usual[base]) for base in MEMBERS if usual.get(base)} if not own.code else {},
        "t": [other.name for other in types.items if other.code != own.code],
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


def type_of(text: str) -> str | None:
    """Which key type of the admin's own it names: its code, an empty one for a type that is not there
    yet, None — it says nothing. ``# type: new`` (services/key_types.NEW_CODE) may be a type as well: one
    made before the word was reserved. The page says the version of a type that is stored, of a new one none."""
    found = _TYPE_RE.match(text)
    if found is None:
        return None
    return "" if found[1] == NEW_CODE and _VERSION_RE.search(text) is None else found[1]
