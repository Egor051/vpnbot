"""Unit tests for the AmneziaWG config validator used by the WARP module."""
from __future__ import annotations

import re

import pytest

from warp.config_validator import (
    WarpConfig,
    WarpConfigError,
    extract_allowed_ips,
    validate_amnezia_config,
)

VALID_AMNEZIA = """\
[Interface]
PrivateKey = aGVsbG8gd29ybGQgcHJpdmF0ZSBrZXkgYmFzZTY0AA=
Address = 10.0.0.2/32
DNS = 1.1.1.1
Jc = 4
Jmin = 40
Jmax = 70
S1 = 50
S2 = 100
H1 = 1
H2 = 2
H3 = 3
H4 = 4

[Peer]
PublicKey = cHVibGljIGtleSBiYXNlNjQgZW5jb2RlZCB2YWx1ZQA=
PresharedKey = cHJlc2hhcmVkIGtleSBiYXNlNjQgZW5jb2RlZCBhYQA=
AllowedIPs = 149.154.160.0/20, 91.108.4.0/22, 8.8.8.8/32
Endpoint = 198.51.100.10:51820
"""

PLAIN_WIREGUARD = """\
[Interface]
PrivateKey = aGVsbG8gd29ybGQgcHJpdmF0ZSBrZXkgYmFzZTY0AA=
Address = 10.0.0.2/32

[Peer]
PublicKey = cHVibGljIGtleSBiYXNlNjQgZW5jb2RlZCB2YWx1ZQA=
AllowedIPs = 0.0.0.0/0
Endpoint = 198.51.100.10:51820
"""


def test_valid_amnezia_config_returns_allowed_ips() -> None:
    result = validate_amnezia_config(VALID_AMNEZIA)
    assert isinstance(result, WarpConfig)
    assert result.allowed_ips == ("149.154.160.0/20", "91.108.4.0/22", "8.8.8.8/32")


def test_allowed_ips_not_modified() -> None:
    """The CIDR list must be extracted verbatim, never normalised or replaced."""
    original = "AllowedIPs = 149.154.160.0/20,91.108.4.0/22 , 2001:db8::/32"
    config = VALID_AMNEZIA.replace(
        "AllowedIPs = 149.154.160.0/20, 91.108.4.0/22, 8.8.8.8/32", original
    )
    result = validate_amnezia_config(config)
    assert result.allowed_ips == ("149.154.160.0/20", "91.108.4.0/22", "2001:db8::/32")
    # The single AllowedIPs line in the source config is untouched.
    assert original in config


def test_extract_allowed_ips_preserves_tokens() -> None:
    assert extract_allowed_ips("AllowedIPs = 10.0.0.0/8") == ("10.0.0.0/8",)
    assert extract_allowed_ips("AllowedIPs = a, b ,c,") == ("a", "b", "c")


def test_missing_interface_section_rejected() -> None:
    config = VALID_AMNEZIA.replace("[Interface]", "[Iface]")
    with pytest.raises(WarpConfigError, match="Interface"):
        validate_amnezia_config(config)


def test_missing_peer_section_rejected() -> None:
    config = VALID_AMNEZIA.replace("[Peer]", "[Friend]")
    with pytest.raises(WarpConfigError, match="Peer"):
        validate_amnezia_config(config)


@pytest.mark.parametrize("field", ["PrivateKey", "PublicKey", "Endpoint"])
def test_missing_required_field_rejected(field: str) -> None:
    config = "\n".join(line for line in VALID_AMNEZIA.splitlines() if not line.startswith(field))
    with pytest.raises(WarpConfigError, match=field):
        validate_amnezia_config(config)


def test_plain_wireguard_rejected() -> None:
    with pytest.raises(WarpConfigError, match="WireGuard"):
        validate_amnezia_config(PLAIN_WIREGUARD)


@pytest.mark.parametrize("marker", ["Jc", "S1", "S2"])
def test_missing_amnezia_marker_rejected(marker: str) -> None:
    config = "\n".join(
        line for line in VALID_AMNEZIA.splitlines() if not line.startswith(f"{marker} ")
    )
    with pytest.raises(WarpConfigError, match="WireGuard"):
        validate_amnezia_config(config)


def test_empty_allowed_ips_rejected() -> None:
    config = VALID_AMNEZIA.replace(
        "AllowedIPs = 149.154.160.0/20, 91.108.4.0/22, 8.8.8.8/32", "AllowedIPs = "
    )
    with pytest.raises(WarpConfigError, match="AllowedIPs"):
        validate_amnezia_config(config)


def test_missing_allowed_ips_line_rejected() -> None:
    config = "\n".join(
        line for line in VALID_AMNEZIA.splitlines() if not line.startswith("AllowedIPs")
    )
    with pytest.raises(WarpConfigError, match="AllowedIPs"):
        validate_amnezia_config(config)


def test_invalid_cidr_rejected() -> None:
    config = VALID_AMNEZIA.replace(
        "AllowedIPs = 149.154.160.0/20, 91.108.4.0/22, 8.8.8.8/32",
        "AllowedIPs = 10.0.0.0/8, not-a-cidr, also-bad",
    )
    with pytest.raises(WarpConfigError, match="некорректные CIDR"):
        validate_amnezia_config(config)


# ── hook filter: keys read the way awg-quick reads them (audit Z11-001) ───────
#
# awg-quick (bash ``read -r``, run as root) drops NUL bytes and trims every
# ``[[:space:]]`` character around the key, then matches it case-insensitively.
# Each payload below is a root hook to awg-quick; the old ``^[ \t]*PostUp`` regex
# let the first four through.

_HOOK_PAYLOADS = [
    pytest.param("Post\x00Up = touch /tmp/pwned", id="nul_inside_key"),
    pytest.param("\x0bPostUp = touch /tmp/pwned", id="vertical_tab_prefix"),
    pytest.param("\x0cPreDown = touch /tmp/pwned", id="form_feed_prefix"),
    pytest.param(" PostUp = touch /tmp/pwned", id="unicode_space_prefix"),
    pytest.param("postdown=touch /tmp/pwned", id="lowercase_no_spaces"),
    pytest.param("PreUp", id="bare_key_without_equals"),
    pytest.param("PostUp\r= touch /tmp/pwned", id="carriage_return_before_equals"),
]


def _with_interface_line(line: str) -> str:
    return VALID_AMNEZIA.replace("Jc = 4\n", f"Jc = 4\n{line}\n")


@pytest.mark.parametrize("line", _HOOK_PAYLOADS)
def test_hook_spelled_any_way_awg_quick_accepts_is_rejected(line: str) -> None:
    with pytest.raises(WarpConfigError):
        validate_amnezia_config(_with_interface_line(line))


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("Jmin = 40\x01", id="soh"),
        pytest.param("Jmin = 40\x7f", id="del"),
        pytest.param("Jmin\x1e= 40", id="record_separator"),
    ],
)
def test_control_characters_are_rejected(line: str) -> None:
    with pytest.raises(WarpConfigError):
        validate_amnezia_config(_with_interface_line(line))


def test_non_ascii_key_is_rejected() -> None:
    with pytest.raises(WarpConfigError):
        # "P\u043estup": a Cyrillic "o" — not a hook to awg-quick, but no real key is non-ASCII.
        validate_amnezia_config(_with_interface_line("P\u043estup = x"))


def test_hook_text_in_a_comment_or_value_is_not_a_hook() -> None:
    config = _with_interface_line("# PostUp = documented, not executed")
    config = config.replace("Address = 10.0.0.2/32", "Address = 10.0.0.2/32 # PostUp = x")
    assert validate_amnezia_config(config).allowed_ips


def test_every_allowed_ips_line_is_collected_and_indentation_is_fine() -> None:
    config = VALID_AMNEZIA.replace(
        "AllowedIPs = 149.154.160.0/20, 91.108.4.0/22, 8.8.8.8/32",
        "  AllowedIPs = 149.154.160.0/20\nallowedips = 91.108.4.0/22 # telegram",
    )
    assert validate_amnezia_config(config).allowed_ips == ("149.154.160.0/20", "91.108.4.0/22")


# Invariant (cross-zone follow-up to Z08-001): a line outside the per-section key
# allowlist is refused on upload with a message naming the line — the same rule
# the root install helper applies.
@pytest.mark.parametrize(
    ("old", "new", "fragment"),
    [
        pytest.param("Jc = 4\n", "Jc = 4\nSaveConfig = true\n", "saveconfig", id="saveconfig"),
        pytest.param("Jc = 4\n", "Jc = 4\nFWMARK = 1\n", "fwmark", id="fwmark-upper"),
        pytest.param("Endpoint = ", "Address = 10.0.0.9/32\nEndpoint = ", "address", id="interface-key-in-peer"),
        pytest.param("[Interface]\n", "Jc = 4\n[Interface]\n", "1:", id="before-first-section"),
        pytest.param("[Peer]\n", "[Interface]\n[Peer]\n", "[Interface]", id="duplicate-interface"),
        pytest.param("[Peer]\n", "[Peer] = x\n", "[Peer]", id="header-with-value"),
        pytest.param("Jc = 4\n", "Jc = 4\nJmin\n", "6:", id="bare-key"),
    ],
)
def test_key_outside_the_allowlist_is_rejected(old: str, new: str, fragment: str) -> None:
    config = VALID_AMNEZIA.replace(old, new, 1)
    assert config != VALID_AMNEZIA
    with pytest.raises(WarpConfigError, match=re.escape(fragment)):
        validate_amnezia_config(config)
