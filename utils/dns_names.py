"""DNS-name checks for the bot: one pattern, one function (audit Z06-009 follow-up).

The last label is letters (``com``) or an IDN TLD in punycode (``xn--p1ai`` = .рф).
Before, the bot's copies accepted letters only, so a domain under .рф passed the
certificate helper (Z06-009) but was refused by the wizard and the first setup.

The root helpers that run outside the repo cannot import this module; each carries
the same pattern verbatim, and tests/test_dns_name_patterns.py keeps every copy
equal to the patterns here:
    scripts/wizard/vpn-bot-wizard-lib, scripts/vpn-bot-protocol-install,
    scripts/vpn-bot-cert, scripts/vpn-bot-site.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

# One label: 1 to 63 of [a-z0-9-], not starting or ending with "-".
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# The last label: letters, or an IDN TLD in punycode.
TLD = r"(?:[a-z]{2,63}|xn--[a-z0-9](?:[a-z0-9-]{0,57}[a-z0-9])?)"
# A name of at least two labels, at most 253 characters (also a zone's name).
DNS_NAME_PATTERN = rf"^(?=.{{1,253}}$)({LABEL}\.)+{TLD}$"
# The same, optionally under a leading wildcard label ("*.example.com").
WILDCARD_DNS_NAME_PATTERN = rf"^(?=.{{1,253}}$)(\*\.)?({LABEL}\.)+{TLD}$"

_DNS_NAME_RE = re.compile(DNS_NAME_PATTERN)
_WILDCARD_DNS_NAME_RE = re.compile(WILDCARD_DNS_NAME_PATTERN)


def is_dns_name(value: str, *, wildcard: bool = False) -> bool:
    """Whether *value* is a lowercase DNS name (``wildcard``: "*." allowed first).

    The whole string must match — a trailing newline does not slip through ``$``.
    """
    pattern = _WILDCARD_DNS_NAME_RE if wildcard else _DNS_NAME_RE
    return pattern.fullmatch(value) is not None


# A certificate's names. scripts/vpn-bot-cert and scripts/wizard/vpn-bot-wizard-lib carry the
# same two rules (tests/test_dns_name_patterns.py compares them).


def covers(san: Sequence[str], name: str) -> bool:
    """Whether a certificate with the names *san* is accepted for *name*: the name itself, or a
    wildcard over exactly one label (``*.example.com`` covers a.example.com, not a.b.example.com)."""
    name = name.lower().rstrip(".")
    for entry in (e.lower() for e in san):
        if entry == name:
            return True
        if entry.startswith("*.") and name.count(".") == entry.count(".") and name.split(".", 1)[1] == entry[2:]:
            return True
    return False


def fold_names(names: Sequence[str], *, keep: Sequence[str] = ()) -> tuple[list[str], list[str]]:
    """(the names to ask for, the ones a wildcard among them covers): Let's Encrypt refuses
    both in one order. *keep*: never left out."""
    wild = [n for n in names if n.startswith("*.")]
    dropped = [n for n in names if not n.startswith("*.") and n not in keep and covers(wild, n)]
    return [n for n in names if n not in dropped], dropped


def with_wildcard(names: Sequence[str]) -> list[str]:
    """*names* and the pair every certificate of the bot has: its domain (the first name) and
    ``*.<domain>`` — the domain the server works on, not its whole zone."""
    domain = names[0].removeprefix("*.")
    return list(dict.fromkeys([*names, domain, f"*.{domain}"]))
