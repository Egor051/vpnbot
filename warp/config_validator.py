"""Parsing and validation of AmneziaWG (``awg-quick``) client configs.

The validator is intentionally strict: it rejects plain WireGuard configs (which
lack the AmneziaWG obfuscation fields) and configs missing the keys required to
establish the tunnel. ``AllowedIPs`` is extracted verbatim and never rewritten —
the user decides which traffic flows through the tunnel.

Keys are read the way ``awg-quick`` reads them, not with a line regex. awg-quick
(a wg-quick fork, run as root) splits on ``\\n`` with bash ``read -r`` — which
silently drops NUL bytes — strips the ``#`` comment, takes everything before the
first ``=`` as the key, trims every ``[[:space:]]`` character (``\\v`` and ``\\f``
included) and compares case-insensitively. A regex anchored on ``[ \\t]*`` missed
``Post\\0Up = …`` and ``\\vPostUp = …``, both of which awg-quick runs as a root
hook. :func:`config_lines` reproduces that normalisation, and control characters
are refused outright, so what is checked here is what awg-quick will execute.
The install helper (scripts/vpn-bot-warp-install) repeats the same checks on the
exact bytes it writes; this module is the early, user-facing copy.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterator
from dataclasses import dataclass

from i18n import t


class WarpConfigError(ValueError):
    """Raised when an uploaded config is not a valid AmneziaWG client config."""


@dataclass(frozen=True, slots=True)
class WarpConfig:
    """Result of a successful validation.

    ``allowed_ips`` preserves the exact CIDR tokens from the ``AllowedIPs`` lines
    (order and content unchanged; several lines are concatenated in file order,
    as WireGuard accumulates them).
    """

    allowed_ips: tuple[str, ...]


# Fields that distinguish AmneziaWG from plain WireGuard. If none of the
# obfuscation fields are present the config is a regular WireGuard config and is
# rejected. ``Jc``, ``S1`` and ``S2`` are the canonical markers checked here.
_AMNEZIA_MARKERS = ("Jc", "S1", "S2")

# Keys awg-quick executes as root shell commands. ``SaveConfig`` is not here: it
# writes the running state back to the file but runs nothing.
HOOK_KEYS = frozenset({"preup", "postup", "predown", "postdown"})

# C0 controls and DEL, except TAB, LF and CR. A real config never carries them,
# and bash ``read`` drops NUL, which is how ``Post\0Up`` became ``PostUp``.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class ConfigLine:
    """One config line as awg-quick sees it: lower-cased key and raw value."""

    key: str
    value: str


def config_lines(text: str) -> Iterator[ConfigLine]:
    """Yield ``(key, value)`` for every line, normalised like awg-quick.

    The comment is cut at the first ``#``, the key is everything before the first
    ``=`` (the whole line when there is none — awg-quick then uses it as both key
    and value), and both are stripped of all whitespace (``str.strip`` covers a
    superset of bash ``[[:space:]]``). A lone ``\\r`` is treated as a line break, so
    nothing can hide behind a carriage return on either side.
    """
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    for raw in normalised.split("\n"):
        stripped = raw.split("#", 1)[0]
        key, sep, value = stripped.partition("=")
        yield ConfigLine(key=key.strip().lower(), value=(value if sep else key).strip())


def unsafe_config_reason(text: str) -> str | None:
    """Return why *text* must never reach awg-quick, or None when it is safe.

    Refuses control characters, non-ASCII keys and every hook key in any spelling
    awg-quick would still recognise.
    """
    if _CONTROL_RE.search(text):
        return t("warp_config_err_control_chars")
    for line in config_lines(text):
        if not line.key.isascii():
            return t("warp_config_err_non_ascii_key")
        if line.key in HOOK_KEYS:
            return t("warp_config_err_hooks")
    return None


def _has_section(text: str, name: str) -> bool:
    return re.search(rf"^[ \t]*\[{re.escape(name)}\][ \t]*$", text, re.MULTILINE) is not None


def _has_field(text: str, key: str) -> bool:
    return re.search(rf"^[ \t]*{re.escape(key)}[ \t]*=", text, re.MULTILINE) is not None


def extract_allowed_ips(text: str) -> tuple[str, ...]:
    """Extract the ``AllowedIPs`` CIDR tokens verbatim, without modifying them.

    Every ``AllowedIPs`` line counts: WireGuard accumulates them, and reading only
    the first one under-reported the routed set.
    """
    tokens: list[str] = []
    for line in config_lines(text):
        if line.key == "allowedips":
            tokens.extend(token.strip() for token in line.value.split(",") if token.strip())
    return tuple(tokens)


def validate_amnezia_config(text: str) -> WarpConfig:
    """Validate an AmneziaWG client config, returning the parsed result.

    Raises ``WarpConfigError`` with a user-facing message on the first problem.
    """
    # Checked first: nothing below may be fooled by a byte awg-quick reads
    # differently from this module.
    unsafe = unsafe_config_reason(text)
    if unsafe is not None:
        raise WarpConfigError(unsafe)

    if not _has_section(text, "Interface"):
        raise WarpConfigError(t("warp_config_err_no_section", section="[Interface]"))
    if not _has_section(text, "Peer"):
        raise WarpConfigError(t("warp_config_err_no_section", section="[Peer]"))

    for key in ("PrivateKey", "PublicKey", "Endpoint"):
        if not _has_field(text, key):
            raise WarpConfigError(t("warp_config_err_no_field", field=key))

    missing_markers = [marker for marker in _AMNEZIA_MARKERS if not _has_field(text, marker)]
    if missing_markers:
        raise WarpConfigError(t("warp_config_err_plain_wireguard", fields=", ".join(missing_markers)))

    allowed_ips = extract_allowed_ips(text)
    if not allowed_ips:
        raise WarpConfigError(t("warp_config_err_no_allowed_ips"))

    invalid = []
    for token in allowed_ips:
        try:
            ipaddress.ip_network(token, strict=False)
        except ValueError:
            invalid.append(token)
    if invalid:
        raise WarpConfigError(t("warp_config_err_bad_cidr", cidrs=", ".join(invalid)))

    return WarpConfig(allowed_ips=allowed_ips)
