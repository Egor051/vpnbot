"""The formats of ``MTPROTO_SECRET`` and their one normal form (audit Z04-039).

A static MTProto secret is pasted by an operator, and Telegram's clients accept it
in more than one spelling: the 16-byte key as 32 hex digits ("plain"), the same key
behind a ``dd`` prefix (random padding, "dd"), or a fake-TLS secret: ``ee``, the key,
then the hex of the domain ("ee"). Each also travels base64-encoded. The bot builds
two links from the plain key — as is and with ``dd`` in front — so a secret pasted
WITH the prefix gave a broken ``dddd…`` second link.

:func:`classify` names the format and gives the secret in its normal form: lower-case
hex, the ``dd`` prefix taken off (the link builder adds it back), a fake-TLS secret
kept whole (it has no ``dd`` variant). Anything else is ``invalid``: the settings
turn MTProto's static links off with a WARNING (the bot still starts), and the admin
panel shows the class. Never the secret: a class is all this module prints.

Phase 1 of scripts/deploy.sh runs this file as a script on the host, the secret on
stdin (never in argv, which ``/proc`` shows), and prints the class it gets back — so
the deploy and the bot cannot disagree about a format. Standard library only.
"""

from __future__ import annotations

import base64
import binascii
import re
import sys
from dataclasses import dataclass

PLAIN = "plain"
DD = "dd"
EE = "ee"
INVALID = "invalid"
EMPTY = ""

KEY_BYTES = 16
# A fake-TLS secret: 0xee, the key, then a domain name (at most 253 bytes).
_MAX_DOMAIN_BYTES = 253
# Longer than any valid spelling (the base64 of the longest fake-TLS secret is
# ~360 characters, its hex 540): bounds the work done on an untrusted value.
MAX_INPUT_CHARS = 600

_HEX = re.compile(r"[0-9a-f]+")
_BASE64 = re.compile(r"[A-Za-z0-9+/_-]+={0,2}")


@dataclass(frozen=True, slots=True)
class MtprotoSecret:
    """A secret's format and its normal form ("" when empty or invalid)."""

    kind: str
    value: str

    @property
    def usable(self) -> bool:
        return self.kind in {PLAIN, DD, EE}


def _from_bytes(raw: bytes) -> MtprotoSecret:
    if len(raw) == KEY_BYTES:
        return MtprotoSecret(PLAIN, raw.hex())
    if len(raw) == KEY_BYTES + 1 and raw[0] == 0xDD:
        return MtprotoSecret(DD, raw[1:].hex())
    if KEY_BYTES + 2 <= len(raw) <= KEY_BYTES + 1 + _MAX_DOMAIN_BYTES and raw[0] == 0xEE:
        return MtprotoSecret(EE, raw.hex())
    return MtprotoSecret(INVALID, "")


def _base64_bytes(text: str) -> bytes | None:
    if not _BASE64.fullmatch(text):
        return None
    body = text.rstrip("=").replace("+", "-").replace("/", "_")
    try:
        return base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError):
        return None


def classify(value: str) -> MtprotoSecret:
    """Name the format of an ``MTPROTO_SECRET`` value and normalise it."""
    text = value.strip()
    if not text:
        return MtprotoSecret(EMPTY, "")
    if len(text) > MAX_INPUT_CHARS:
        return MtprotoSecret(INVALID, "")
    lowered = text.lower()
    if _HEX.fullmatch(lowered) and len(lowered) % 2 == 0:
        result = _from_bytes(bytes.fromhex(lowered))
        if result.usable:
            return result
    decoded = _base64_bytes(text)
    if decoded is not None:
        return _from_bytes(decoded)
    return MtprotoSecret(INVALID, "")


def normalized(value: str) -> str:
    """The normal form of a secret, or the value itself when it is not one
    (a stored secret is never lost: an unknown spelling is shown as it was)."""
    result = classify(value)
    return result.value if result.usable else value


def main() -> int:
    # The secret comes on stdin: argv would show it in /proc. Read with a bound.
    data = sys.stdin.read(MAX_INPUT_CHARS + 2)
    print(classify(data).kind or "empty")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
