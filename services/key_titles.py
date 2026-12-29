"""What a key type is called wherever a person reads it — the one place for it.

The buttons and cards of the bot, both «Создать ключ» wizards, the plans and the choice of a
subscription all take the name here, in the reader's language: ``VLESS TCP``,
``VLESS XHTTP · Базовый``, ``Hysteria2``. The page of the template editor has the same names in
its own strings (miniapp/strings.js); tests/test_key_titles.py compares the two.

A key type of the admin's own (services/key_types.py) is called what the admin called it, on every
one of those screens: the bot hands its catalog of them over once (:func:`name_types_by`). It is
for the words on a screen only — whatever builds a link or a composition is given its types.

Not what a client shows: ``{proto}`` and ``{profile}`` of a key's name are
services/key_templates.PROTO_NAMES, and a document writes the words of
services/template_document.MEMBER_WORDS.
"""

from __future__ import annotations

from i18n import t
from models.dto import VpnKey
from services.key_naming import key_member_name
from services.key_templates import MEMBERS
from services.key_types import FINGERPRINT, KeyTypeCatalog, KeyTypes
from services.protocol_availability import Protocol

# The protocols a subscription is described with: a switch of the server, not one key type.
PROTOCOL_TITLES: dict[Protocol, str] = {
    Protocol.XRAY: "VLESS TCP", Protocol.XHTTP: "VLESS XHTTP", Protocol.HYSTERIA2: "Hysteria2",
}


_catalog = KeyTypeCatalog()


def name_types_by(catalog: KeyTypeCatalog) -> None:
    """The admin's own key types are called what *catalog* says from now on."""
    global _catalog
    _catalog = catalog


def own_types() -> KeyTypes:
    """The admin's own key types, for a screen that lists them."""
    return _catalog.snapshot


def member_title(member: str) -> str:
    """The name of a key type (services/key_templates.MEMBERS, or ``own:<code>``); another word, and
    a type that is gone — as it is."""
    if member in MEMBERS:
        return t(f"tpl_member_{member}")
    own = own_types().of(member)
    return own.name if own is not None else member


def key_type_title(key: VpnKey) -> str:
    """:func:`member_title` of an issued key; one of a type that is gone is called by its base."""
    own = own_types().get(key.own_type)
    return own.name if own is not None else member_title(key_member_name(key))


def type_fingerprint(key: VpnKey) -> str | None:
    """The TLS fingerprint the type of an issued key sets for it; None: the key's own one counts."""
    own = own_types().get(key.own_type)
    return own.text(FINGERPRINT) if own is not None and own.base == key_member_name(key) else None


def type_sets_fingerprint(code: str | None) -> str | None:
    """:func:`type_fingerprint` of a key that is only being made, by the code of its type."""
    own = own_types().get(code)
    return own.text(FINGERPRINT) if own is not None else None


def slot_title(name: str) -> str:
    """The name of a plan's entry (services/key_bundles.member_audit_name): ``VLESS TCP · relay ru1``."""
    member, _, relay = name.partition("_relay_")
    title = member_title(member)
    return f"{title} · {t('tpl_route_relay', relay=relay)}" if relay else title
