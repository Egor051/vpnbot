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


# The keys a WARP client config may carry, per section, lower-cased (awg-quick
# compares keys case-insensitively). Collected from what such a config holds
# (docs/warp.md: the client key and address, the AmneziaWG obfuscation set, the
# peer's key, endpoint and AllowedIPs) and from what the install helper itself
# rewrites (DNS is dropped, Table forced to auto, PersistentKeepalive added).
# Anything else is refused — SaveConfig, FwMark (it would override the mark
# Table = auto puts on the WireGuard socket, the loop protection), a typo.
# scripts/vpn-bot-warp-install repeats both sets on the bytes it installs; a
# parity test keeps the copies equal.
INTERFACE_KEYS = frozenset(
    {
        "privatekey", "address", "dns", "mtu", "table",
        "jc", "jmin", "jmax",
        "s1", "s2", "s3", "s4",
        "h1", "h2", "h3", "h4",
        "i1", "i2", "i3", "i4", "i5",
    }
)
PEER_KEYS = frozenset({"publickey", "presharedkey", "allowedips", "endpoint", "persistentkeepalive"})
_SECTION_KEYS = {"[interface]": INTERFACE_KEYS, "[peer]": PEER_KEYS}


@dataclass(frozen=True, slots=True)
class ConfigLine:
    """One config line as awg-quick sees it: lower-cased key and raw value.

    ``has_separator`` is False for a line without ``=`` (awg-quick then reads the
    whole line as both key and value).
    """

    key: str
    value: str
    has_separator: bool = True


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
        yield ConfigLine(key=key.strip().lower(), value=(value if sep else key).strip(), has_separator=bool(sep))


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


def disallowed_line_reason(text: str) -> str | None:
    """Return why a line of *text* is outside the per-section key allowlist, or None.

    Refuses content before the first section header, a header other than
    ``[Interface]``/``[Peer]`` (or one with ``=`` on its line), a second
    ``[Interface]``, a line without ``=`` and a key outside its section's set.
    Blank and comment-only lines are skipped.
    """
    allowed: frozenset[str] | None = None
    interfaces = 0
    for number, line in enumerate(config_lines(text), start=1):
        if not line.key and not line.has_separator:
            continue
        if line.key.startswith("["):
            section = _SECTION_KEYS.get(line.key)
            if section is None or line.has_separator:
                return t("warp_config_err_unknown_section", line=number)
            if line.key == "[interface]":
                interfaces += 1
                if interfaces > 1:
                    return t("warp_config_err_duplicate_interface", line=number)
            allowed = section
            continue
        if allowed is None:
            return t("warp_config_err_before_section", line=number)
        if not line.has_separator:
            return t("warp_config_err_not_key_value", line=number)
        if line.key not in allowed:
            return t("warp_config_err_unknown_key", line=number, name=line.key[:40])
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

    disallowed = disallowed_line_reason(text)
    if disallowed is not None:
        raise WarpConfigError(disallowed)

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
