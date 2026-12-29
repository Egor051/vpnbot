"""What a key type is called wherever a person reads it — the one place for it.

The buttons and cards of the bot, both «Создать ключ» wizards, the plans and the choice of a
subscription all take the name here, in the reader's language: ``VLESS TCP``,
``VLESS XHTTP · Базовый``, ``Hysteria2``. The page of the template editor has the same names in
its own strings (miniapp/strings.js); tests/test_key_titles.py compares the two.

Not what a client shows: ``{proto}`` and ``{profile}`` of a key's name are
services/key_templates.PROTO_NAMES, and a document writes the words of
services/template_document.MEMBER_WORDS.
"""

from __future__ import annotations

from i18n import t
from models.dto import VpnKey
from services.key_naming import key_member_name
from services.key_templates import MEMBERS
from services.protocol_availability import Protocol

# The protocols a subscription is described with: a switch of the server, not one key type.
PROTOCOL_TITLES: dict[Protocol, str] = {
    Protocol.XRAY: "VLESS TCP", Protocol.XHTTP: "VLESS XHTTP", Protocol.HYSTERIA2: "Hysteria2",
}


def member_title(member: str) -> str:
    """The name of a key type (services/key_templates.MEMBERS); another word — as it is."""
    return t(f"tpl_member_{member}") if member in MEMBERS else member


def key_type_title(key: VpnKey) -> str:
    """:func:`member_title` of an issued key."""
    return member_title(key_member_name(key))


def slot_title(name: str) -> str:
    """The name of a plan's entry (services/key_bundles.member_audit_name): ``VLESS TCP · relay ru1``."""
    member, _, relay = name.partition("_relay_")
    return f"{member_title(member)} · {t('tpl_route_relay', relay=relay)}" if relay else member_title(member)
