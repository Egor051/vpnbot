"""An operator's SSH key on the relays (docs/relay.md «Adding your SSH key»).

«🔑 Добавить мой SSH-ключ» (the relay's card, the «no personal key» alert): a superadmin
sends ONE public key line; the bot checks it here, the agent (``authorized-key-add``,
scripts/vpn-relay-agent, v10) checks it again — untrusted input on both sides — and
appends it to root's ``authorized_keys`` as a personal key. The rules are the agent's
``parse_operator_key`` (tests/test_relay_operator_keys.py runs both on the same lines):

* ONE line ``<type> <base64> [comment]``, the type one of :data:`OPERATOR_KEY_TYPES`,
  ssh-rsa at least :data:`RSA_MIN_BITS` bits;
* NO options (``command=``, ``from=``, ``restrict`` …): a line with options is not
  "your own key";
* the blob is the key it says it is (here: ``cryptography``'s SSH parser, already a
  dependency of the bot — no new one; on the relay: its own parser and ``ssh-keygen -l``);
* a comment of printable characters, at most :data:`MAX_KEY_COMMENT`.

The keys that went through are kept in the bot's settings (``schema_meta``
:data:`OPERATOR_KEYS_META_KEY`, the newest :data:`OPERATOR_KEYS_MAX`) and pushed to every
relay the bot pairs from then on (services/relays.py), so a new relay has its operator's
key before its first deploy turns key-only on.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.serialization import load_ssh_public_key

from services.errors import InvalidOperation

# The agent's OPERATOR_KEY_TYPES / RSA_MIN_BITS / RSA_MAX_BITS / MAX_KEY_COMMENT /
# MAX_KEY_STDIN / PRIVATE_KEY_MARKERS (tests/test_relay_operator_keys.py holds them together).
OPERATOR_KEY_TYPES = ("ssh-ed25519", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384", "ecdsa-sha2-nistp521", "ssh-rsa")
RSA_MIN_BITS = 3072
RSA_MAX_BITS = 16384
MAX_KEY_COMMENT = 200
MAX_KEY_LINE = 16384
# What only a PRIVATE key holds: PEM/OpenSSH («-----BEGIN … PRIVATE KEY-----») and PuTTY's .ppk.
PRIVATE_KEY_MARKERS = ("PRIVATE KEY", "PuTTY-User-Key-File")
# schema_meta: a JSON list of the key lines the bot pushes to a new relay (newest last).
OPERATOR_KEYS_META_KEY = "relay_operator_ssh_keys"
OPERATOR_KEYS_MAX = 8
# Why a line is refused (the agent's ``authorized_key.refused``); the i18n key is
# ``relay_ssh_key_<reason>``.
KEY_REASONS = ("one_line", "private", "format", "options", "type", "rsa_short", "keygen", "bot_key")

_ANY_KEY_TYPE = re.compile(
    r"(?:ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp(?:256|384|521)"
    r"|sk-(?:ssh-ed25519|ecdsa-sha2-nistp256)@openssh\.com)(?:-cert-v01@openssh\.com)?"
)
_KEY_BLOB = re.compile(r"[A-Za-z0-9+/]+={0,2}")
_CURVES = {"ecdsa-sha2-nistp256": "secp256r1", "ecdsa-sha2-nistp384": "secp384r1", "ecdsa-sha2-nistp521": "secp521r1"}
_LABELS = {"ssh-ed25519": "ED25519", "ssh-rsa": "RSA"}


@dataclass(frozen=True, slots=True)
class OperatorKey:
    """One accepted public key: what goes into authorized_keys, nothing else."""

    type: str
    blob: str
    comment: str
    bits: int

    @property
    def line(self) -> str:
        return f"{self.type} {self.blob}" + (f" {self.comment}" if self.comment else "")

    @property
    def fingerprint(self) -> str:
        """OpenSSH's ``SHA256:<base64, no padding>`` (what ``ssh-keygen -l`` prints)."""
        digest = hashlib.sha256(base64.b64decode(self.blob)).digest()
        return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")

    @property
    def label(self) -> str:
        return _LABELS.get(self.type, "ECDSA")

    @property
    def tag(self) -> str:
        """10 hex characters naming the key in callback data (64 bytes at most)."""
        return hashlib.sha256(self.blob.encode("ascii")).hexdigest()[:10]


def keys_tag(lines: Sequence[str]) -> str:
    """A list of keys in callback data: another key, or another comment, gives another one."""
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:16]


def _refused(reason: str, message: str, **params: object) -> InvalidOperation:
    return InvalidOperation(message, key=f"relay_ssh_key_{reason}", params=params)


def refusal_reason(exc: InvalidOperation) -> str | None:
    """The agent-side reason of a refusal this module raised (None: not one of them)."""
    key = exc.key or ""
    reason = key.removeprefix("relay_ssh_key_")
    return reason if key.startswith("relay_ssh_key_") and reason in KEY_REASONS else None


def parse_operator_key(raw: str) -> OperatorKey:
    """*raw* (what the superadmin sent) as an operator's key, or InvalidOperation with
    the reason (:func:`refusal_reason`) — the agent's parse_operator_key, the same rules."""
    # A private key first, whatever else is wrong with the text: a whole one pasted is many
    # lines, and only the «private» refusal takes the message off the chat.
    if any(marker in raw for marker in PRIVATE_KEY_MARKERS):
        raise _refused("private", "это приватный ключ")
    text = raw[:-1] if raw.endswith("\n") else raw
    text = text[:-1] if text.endswith("\r") else text
    if len(text) > MAX_KEY_LINE or not text.strip() or any(c in text for c in "\r\n\x00"):
        raise _refused("one_line", "одна строка публичного ключа")
    fields = text.strip().split(None, 2)
    ktype = fields[0]
    if ktype not in OPERATOR_KEY_TYPES:
        if _ANY_KEY_TYPE.fullmatch(ktype):
            raise _refused("type", "тип ключа не принимается", type=ktype[:60])
        if any(_ANY_KEY_TYPE.fullmatch(word) for word in text.split()[1:]):
            raise _refused("options", "строка с опциями")
        raise _refused("format", "не строка публичного ключа")
    blob = fields[1] if len(fields) > 1 else ""
    comment = fields[2].strip() if len(fields) > 2 else ""
    if _KEY_BLOB.fullmatch(blob) is None:
        raise _refused("format", "не base64")
    try:
        base64.b64decode(blob, validate=True)
        key = load_ssh_public_key(f"{ktype} {blob}".encode("ascii"))
    except (ValueError, binascii.Error, UnsupportedAlgorithm):
        raise _refused("format", "ключ не читается") from None
    if ktype == "ssh-ed25519":
        if not isinstance(key, ed25519.Ed25519PublicKey):
            raise _refused("format", "не ed25519")
        bits = 256
    elif ktype == "ssh-rsa":
        if not isinstance(key, rsa.RSAPublicKey):
            raise _refused("format", "не RSA")
        bits = key.key_size
        if bits > RSA_MAX_BITS:
            raise _refused("format", "RSA слишком длинный")
        if bits < RSA_MIN_BITS:
            raise _refused("rsa_short", "RSA короче 3072 бит", bits=bits, min=RSA_MIN_BITS)
    else:
        if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != _CURVES[ktype]:
            raise _refused("format", "не ECDSA этой кривой")
        bits = key.curve.key_size
    if comment and (len(comment) > MAX_KEY_COMMENT or not comment.isprintable()):
        raise _refused("format", "комментарий ключа слишком длинный или с управляющими символами")
    return OperatorKey(type=ktype, blob=blob, comment=comment, bits=bits)


def kept_keys(lines: list[str]) -> list[OperatorKey]:
    """The stored lines that still parse, the newest :data:`OPERATOR_KEYS_MAX` (a line
    that no longer parses is dropped; the repository bounds what it reads)."""
    keys: list[OperatorKey] = []
    for line in lines:
        try:
            keys = with_key(keys, parse_operator_key(line))
        except InvalidOperation:
            continue
    return keys


def with_key(keys: list[OperatorKey], key: OperatorKey) -> list[OperatorKey]:
    """*keys* with *key* last (once), the newest :data:`OPERATOR_KEYS_MAX` kept."""
    return [*(k for k in keys if k.blob != key.blob), key][-OPERATOR_KEYS_MAX:]
