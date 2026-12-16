"""One DNS-name pattern: utils/dns_names.py, mirrored verbatim by the root helpers.

Z06-009 taught the certificate helper the IDN TLDs (``xn--p1ai`` = .рф); the
wizard (bot and helper library), the first setup and the protocol installer kept
``[a-z]{2,63}$`` and refused such a domain. The bot now calls one function; the
helpers, which cannot import it, carry the same pattern — pinned equal here.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from utils.dns_names import DNS_NAME_PATTERN, WILDCARD_DNS_NAME_PATTERN, is_dns_name

ROOT = Path(__file__).resolve().parent.parent

# (file, variable) -> the shared pattern it must equal.
_MIRRORS: dict[tuple[str, str], str] = {
    ("scripts/wizard/vpn-bot-wizard-lib", "_DNS_NAME_RE"): WILDCARD_DNS_NAME_PATTERN,
    ("scripts/wizard/vpn-bot-wizard-lib", "_ZONE_RE"): DNS_NAME_PATTERN,
    ("scripts/vpn-bot-protocol-install", "_DNS_NAME_RE"): DNS_NAME_PATTERN,
    ("scripts/vpn-bot-cert", "_NAME_RE"): WILDCARD_DNS_NAME_PATTERN,
    ("scripts/vpn-bot-cert", "_ZONE_RE"): DNS_NAME_PATTERN,
    ("scripts/vpn-bot-site", "_DNS_NAME_RE"): DNS_NAME_PATTERN,
}


def _compiled_pattern(path: str, name: str) -> str:
    text = (ROOT / path).read_text(encoding="utf-8")
    match = re.search(rf'^{re.escape(name)} = re\.compile\(r"(.+)"\)$', text, re.MULTILINE)
    assert match is not None, f"{path}: {name} not found"
    return match.group(1)


@pytest.mark.parametrize(("path", "name"), list(_MIRRORS), ids=[f"{p.rsplit('/', 1)[-1]}:{n}" for p, n in _MIRRORS])
def test_every_helper_mirrors_the_shared_pattern(path: str, name: str) -> None:
    assert _compiled_pattern(path, name) == _MIRRORS[path, name]


def test_no_copy_with_the_letters_only_tld_is_left() -> None:
    offenders = []
    for folder in ("bot", "services", "utils", "config", "scripts", "deploy"):
        for path in (ROOT / folder).rglob("*"):
            if not path.is_file() or path.suffix in {".pyc", ".gz", ".png"}:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if r"\.)+[a-z]{2,63}$" in text:
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


@pytest.mark.parametrize(
    ("value", "wildcard", "ok"),
    [
        ("example.com", False, True),
        ("vpn.example.co.uk", False, True),
        ("xn--80ak6aa92e.xn--p1ai", False, True),  # .рф
        ("sub.xn--p1ai", False, True),
        ("*.example.com", True, True),
        ("*.example.com", False, False),
        ("example", False, False),
        ("example.123", False, False),
        ("example.xn--", False, False),
        ("example.xn--p1ai-", False, False),
        ("-bad.example.com", False, False),
        ("Example.com", False, False),
        ("example.com\n", False, False),  # $ alone would let a trailing newline through
        ("a" * 64 + ".com", False, False),
        (".".join(["a" * 60] * 5) + ".com", False, False),  # over 253
    ],
    ids=[
        "plain", "subdomains", "idn_tld", "idn_tld_sub", "wildcard", "wildcard_not_allowed", "one_label",
        "numeric_tld", "empty_punycode", "punycode_dash_end", "label_dash", "upper_case", "trailing_newline",
        "label_too_long", "name_too_long",
    ],
)
def test_is_dns_name(value: str, wildcard: bool, ok: bool) -> None:
    assert is_dns_name(value, wildcard=wildcard) is ok


def test_the_wizard_takes_an_idn_domain_and_its_zone() -> None:
    from services.wizard_modes import MODES, WizardParamError

    cert = MODES["cert"]
    params = cert.validate({"names": "vpn.xn--80ak6aa92e.xn--p1ai,*.xn--80ak6aa92e.xn--p1ai", "zone": "xn--80ak6aa92e.xn--p1ai"})
    assert params["zone"] == "xn--80ak6aa92e.xn--p1ai"
    with pytest.raises(WizardParamError):
        cert.validate({"names": "vpn.example.123"})


def test_the_helper_library_takes_an_idn_domain_too() -> None:
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("wizard_lib_dns", str(ROOT / "scripts" / "wizard" / "vpn-bot-wizard-lib"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    lib = importlib.util.module_from_spec(spec)
    # Dataclasses look their module up in sys.modules while the module executes.
    sys.modules[loader.name] = lib
    try:
        loader.exec_module(lib)
        assert lib._DNS_NAME_RE.match("vpn.xn--80ak6aa92e.xn--p1ai")
        assert lib._ZONE_RE.match("xn--80ak6aa92e.xn--p1ai")
        assert not lib._ZONE_RE.match("example.123")
    finally:
        sys.modules.pop(loader.name, None)
