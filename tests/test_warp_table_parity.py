"""Table T, the hysteria fwmark and its uid come from one place each (audit Z11-032).

awg-quick picks the WARP policy table dynamically (``Table=auto``, the first free
number from 51820 up) and publishes it as the interface's fwmark. Every script
that routes through table T reads it from ``awg show <iface> fwmark`` — never a
literal — and ``vpnbot-hy2-warp-mark`` keeps ``TABLE=51820`` only as the fallback
for when awg cannot name it. The same line carries the hysteria mark and the uid
fallback, and the uninstaller parses that line, so the values it reads are pinned
here against the file itself, not a copy.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HY2_MARK = ROOT / "scripts" / "vpnbot-hy2-warp-mark"
UNINSTALL = ROOT / "deploy" / "helpers" / "vpn-bot-protocol-uninstall"
PROTOCOL_INSTALL = ROOT / "scripts" / "vpn-bot-protocol-install"

# Every script that addresses table T, and the variable it derives T into.
TABLE_READERS = {
    "scripts/vpn-bot-warp-routes": "fw",
    "scripts/vpn-bot-warp-split": "fwmark",
    "scripts/vpn-bot-warp-split-state": "fwmark",
    "scripts/vpnbot-hy2-warp-mark": "fw",
}

FALLBACK_LINE_RE = re.compile(r"^MARK=(0x[0-9a-f]+); TABLE=(\d+); HYUID=(\d+)$", re.M)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@pytest.mark.parametrize("rel", sorted(TABLE_READERS))
def test_every_table_t_reader_asks_awg_for_the_fwmark(rel: str) -> None:
    text = _read(rel)
    var = TABLE_READERS[rel]
    assert re.search(rf'{var}="\$\(awg show "\$\{{?[A-Z_]+[^)]*\}}?" fwmark', text), (
        f"{rel} does not read table T from `awg show <iface> fwmark`"
    )


@pytest.mark.parametrize("rel", sorted(TABLE_READERS))
def test_no_table_t_reader_routes_through_a_literal_51820(rel: str) -> None:
    """51820 may appear only as the hy2 helper's documented fallback."""
    code = [ln for ln in _read(rel).splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    hits = [ln for ln in code if "51820" in ln]
    if rel == "scripts/vpnbot-hy2-warp-mark":
        assert hits == ["MARK=0x3d22; TABLE=51820; HYUID=992"], hits
    else:
        assert hits == [], hits


def test_the_fallback_line_is_one_line_the_uninstaller_can_parse() -> None:
    matches = FALLBACK_LINE_RE.findall(HY2_MARK.read_text(encoding="utf-8"))
    assert matches == [("0x3d22", "51820", "992")]


@pytest.mark.parametrize(
    ("name", "default", "expected"),
    [
        pytest.param("MARK", "0xdead", "0x3d22", id="mark"),
        pytest.param("HYUID", "1", "992", id="uid"),
    ],
)
def test_the_uninstaller_reads_the_values_the_helper_defines(name: str, default: str, expected: str) -> None:
    """Run the uninstaller's own parser over the real helper file."""
    text = UNINSTALL.read_text(encoding="utf-8")
    func = re.search(r"^hy2_mark_value\(\) \{.*?^\}\n", text, re.S | re.M)
    assert func is not None
    script = f'hp() {{ printf "%s" "$1"; }}\nHY2_MARK_HELPER="{HY2_MARK}"\n{func.group(0)}hy2_mark_value {name} {default}\n'
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=10, check=True)
    assert out.stdout == expected


def test_the_uid_fallback_is_the_installers_preferred_uid() -> None:
    """HYUID=992 is only a fallback, but it must name the uid the installer asks for first."""
    m = re.search(r"^HY2_UID\s*=\s*(\d+)", PROTOCOL_INSTALL.read_text(encoding="utf-8"), re.M)
    assert m is not None, "scripts/vpn-bot-protocol-install no longer defines HY2_UID"
    assert FALLBACK_LINE_RE.findall(HY2_MARK.read_text(encoding="utf-8"))[0][2] == m.group(1)


def test_the_mark_is_the_same_in_the_units_comments_and_the_uninstaller() -> None:
    mark = FALLBACK_LINE_RE.findall(HY2_MARK.read_text(encoding="utf-8"))[0][0]
    assert f"hy2_mark_value MARK {mark}" in UNINSTALL.read_text(encoding="utf-8")
    for unit in ("deploy/vpnbot-hy2-warp-mark.service", "deploy/warp-routes-reassert.service"):
        assert f"fwmark {mark} lookup T" in _read(unit), unit
