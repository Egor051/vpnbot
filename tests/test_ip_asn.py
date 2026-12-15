from __future__ import annotations

import gzip
import itertools
import os
import stat
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from adapters import ip_asn

# iptoasn rows: range_start<TAB>range_end<TAB>asn<TAB>country<TAB>description.
# 91.79.3.0/24 is the LTE block from the false-positive report (AS8359, MTS);
# 109.252.72.0/21 covers the paired home-ISP address (AS25513, MGTS).
# The 192.0.2.0/24 row (TEST-NET-1) carries ASN 0 — iptoasn's "unrouted" marker.
_FIXTURE_ROWS = [
    ("91.79.3.0", "91.79.3.255", "8359", "RU", "MTS PJSC"),
    ("109.252.72.0", "109.252.79.255", "25513", "RU", "MGTS PJSC"),
    ("192.0.2.0", "192.0.2.255", "0", "None", "Not routed"),
]
_FIXTURE_TSV = "".join("\t".join(row) + "\n" for row in _FIXTURE_ROWS)

# The seven IPs from the report: one home-ISP address plus six rotating
# carrier addresses inside 91.79.3.0/24.
_REPORT_IPS = [
    "109.252.72.195",
    "91.79.3.141",
    "91.79.3.145",
    "91.79.3.151",
    "91.79.3.189",
    "91.79.3.222",
    "91.79.3.227",
]


@pytest.fixture
def asn_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db = tmp_path / "ip2asn-v4.tsv"
    db.write_text(_FIXTURE_TSV, encoding="utf-8")
    monkeypatch.setenv("IP2ASN_DB_PATH", str(db))
    ip_asn.reset_cache()
    yield db
    ip_asn.reset_cache()


# --------------------------------------------------------------- ASN resolution


@pytest.mark.parametrize(
    "ip",
    ["91.79.3.141", "91.79.3.145", "91.79.3.151", "91.79.3.189", "91.79.3.222", "91.79.3.227"],
)
def test_carrier_ips_collapse_to_one_asn(asn_db: Path, ip: str) -> None:
    assert ip_asn.normalize_ip(ip) == "AS8359"


def test_home_isp_ip_resolves_to_its_asn(asn_db: Path) -> None:
    assert ip_asn.normalize_ip("109.252.72.195") == "AS25513"


def test_lookup_asn_returns_int_or_none(asn_db: Path) -> None:
    assert ip_asn.lookup_asn("91.79.3.141") == 8359
    assert ip_asn.lookup_asn("109.252.72.195") == 25513
    assert ip_asn.lookup_asn("203.0.113.7") is None  # not covered by the table


def test_seven_report_ips_collapse_to_two_networks(asn_db: Path) -> None:
    nets = {ip_asn.normalize_ip(ip) for ip in _REPORT_IPS}
    assert nets == {"AS8359", "AS25513"}
    assert len(nets) == 2  # < the default threshold of 3 -> no alert


# ------------------------------------------------------------------- fallbacks


def test_fallback_to_24_when_asn_unknown(asn_db: Path) -> None:
    # 203.0.113.7 is outside every fixture range -> collapse to its /24.
    assert ip_asn.normalize_ip("203.0.113.7") == "203.0.113.0/24"


def test_unrouted_asn_zero_falls_back_to_24(asn_db: Path) -> None:
    # The covering row has ASN 0 (unrouted), which is treated as "no ASN".
    assert ip_asn.lookup_asn("192.0.2.5") is None
    assert ip_asn.normalize_ip("192.0.2.5") == "192.0.2.0/24"


def test_missing_database_falls_back_to_24(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IP2ASN_DB_PATH", str(tmp_path / "does-not-exist.tsv"))
    ip_asn.reset_cache()
    try:
        assert ip_asn.lookup_asn("91.79.3.141") is None
        assert ip_asn.normalize_ip("91.79.3.141") == "91.79.3.0/24"
    finally:
        ip_asn.reset_cache()


# -------------------------------------------------------------- robust passthrough


@pytest.mark.parametrize("value", ["not-an-ip", "", "999.999.999.999", "1.2.3", "AS8359"])
def test_garbage_is_returned_unchanged(asn_db: Path, value: str) -> None:
    # Must never raise; unparseable input is passed through verbatim.
    assert ip_asn.normalize_ip(value) == value
    assert ip_asn.lookup_asn(value) is None


# Invariant (audit Z04-009): the temporary IPv6 addresses one client rotates inside
# its line's /64 are one network, not one each (which raised false alerts and
# auto-revokes, and put the full addresses in the alert); another /64 is another.
def test_ipv6_addresses_collapse_to_their_64(asn_db: Path) -> None:
    assert ip_asn.normalize_ip("2001:db8:1:2:aaaa::1") == "2001:db8:1:2::/64"
    assert ip_asn.normalize_ip("2001:db8:1:2:bbbb:cccc:dddd:9") == "2001:db8:1:2::/64"
    assert ip_asn.normalize_ip("2001:db8:1:3::1") == "2001:db8:1:3::/64"
    assert ip_asn.normalize_ip("fe80::1%eth0") == "fe80::/64"
    assert ip_asn.lookup_asn("2001:db8::1") is None


# Invariant (audit Z04-009): an IPv4-mapped IPv6 address, as a dual-stack listener
# logs it, is resolved as its IPv4 address.
def test_ipv4_mapped_address_is_resolved_as_ipv4(asn_db: Path) -> None:
    assert ip_asn.normalize_ip("::ffff:91.79.3.141") == "AS8359"
    assert ip_asn.lookup_asn("::ffff:91.79.3.141") == 8359
    assert ip_asn.lookup_country("::ffff:91.79.3.141") == "RU"
    assert ip_asn.normalize_ip("::ffff:192.0.2.5") == "192.0.2.0/24"


# --------------------------------------------------------------- cache reloading


def test_cache_reloads_when_file_changes(asn_db: Path) -> None:
    assert ip_asn.normalize_ip("91.79.3.141") == "AS8359"
    # Rewrite the same path with a different ASN and a different size so the
    # (mtime, size) signature is guaranteed to change; the next lookup reloads.
    asn_db.write_text(
        "91.79.3.0\t91.79.3.255\t64500\tRU\tRENAMED-CARRIER\n",
        encoding="utf-8",
    )
    assert ip_asn.normalize_ip("91.79.3.141") == "AS64500"


# Invariant (audit Z04-008): a lookup never waits for a load running in another
# thread — it answers from the table it already has — and refresh() is the call
# that does the (blocking) reload, meant for a worker thread.
def test_a_lookup_does_not_wait_for_a_load_in_progress(asn_db: Path) -> None:
    assert ip_asn.normalize_ip("91.79.3.141") == "AS8359"
    asn_db.write_text("91.79.3.0\t91.79.3.255\t64500\tRU\tRENAMED-CARRIER\n", encoding="utf-8")
    results: list[str] = []
    ip_asn._LOCK.acquire()  # another thread is loading the new file
    try:
        lookup = threading.Thread(target=lambda: results.append(ip_asn.normalize_ip("91.79.3.141")), daemon=True)
        lookup.start()
        lookup.join(timeout=5)
        finished = not lookup.is_alive()
    finally:
        ip_asn._LOCK.release()
    lookup.join(timeout=5)
    assert finished, "the lookup waited for the load"
    assert results == ["AS8359"]
    assert ip_asn.refresh() == 1
    assert ip_asn.normalize_ip("91.79.3.141") == "AS64500"


# ----------------------------------------------------------------- the country


def test_country_of_an_address(asn_db: Path) -> None:
    """The fallback mode's hub choice keeps relays outside Russia (services/fallback.py)."""
    assert ip_asn.lookup_country("91.79.3.141") == "RU"
    assert ip_asn.lookup_country("not an ip") is None
    assert ip_asn.lookup_country("::1") is None
    assert ip_asn.lookup_country("0.0.0.1") is None


def test_no_database_no_country(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IP2ASN_DB_PATH", str(tmp_path / "missing.tsv"))
    ip_asn.reset_cache()
    assert ip_asn.lookup_country("91.79.3.141") is None
    ip_asn.reset_cache()


# ---------------------------------------------------------------------------
# deploy/update-ip2asn.sh, run against a stub curl: no network is touched.

_UPDATE_SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "update-ip2asn.sh"

# The stub records its argv and "downloads" STUB_GZ to the -o path.
_STUB_CURL = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "${STUB_ARGV}"
out=""
while (( $# )); do
  if [[ "$1" == "-o" ]]; then out="$2"; shift; fi
  shift
done
cp -- "${STUB_GZ}" "${out}"
"""


def _rows_tsv(count: int) -> bytes:
    # TEST-NET-3 addresses, one /32 range per row.
    rows = (f"203.0.113.{i % 256}\t203.0.113.{i % 256}\t64500\tZZ\tExample {i}\n" for i in range(count))
    return "".join(rows).encode()


def _run_update(tmp_path: Path, table: bytes, **env_overrides: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    stub_dir = tmp_path / "stub-bin"
    stub_dir.mkdir()
    curl = stub_dir / "curl"
    curl.write_text(_STUB_CURL, encoding="utf-8")
    curl.chmod(0o755)
    gz = tmp_path / "download.tsv.gz"
    gz.write_bytes(gzip.compress(table))
    argv_file = tmp_path / "curl-argv"
    env = {
        "PATH": f"{stub_dir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "STUB_GZ": str(gz),
        "STUB_ARGV": str(argv_file),
        "IP2ASN_URL": "https://ip2asn.example.net/ip2asn-v4.tsv.gz",
        "IP2ASN_MIN_LINES": "10",
        "IP2ASN_MIN_FREE_KB": "0",
        **env_overrides,
    }
    proc = subprocess.run(  # noqa: S603 — a repository script, a fixed argv
        ["bash", str(_UPDATE_SCRIPT)],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    argv = argv_file.read_text(encoding="utf-8").splitlines() if argv_file.exists() else []
    return proc, argv


def test_update_script_never_follows_a_redirect_off_https(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    proc, argv = _run_update(tmp_path, _rows_tsv(20), IP2ASN_DATA_DIR=str(data))

    assert proc.returncode == 0, proc.stderr
    pairs = list(itertools.pairwise(argv))
    assert ("--proto", "=https") in pairs
    assert ("--proto-redir", "=https") in pairs


def test_update_script_refuses_a_table_over_the_size_cap(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    live = data / "ip2asn-v4.tsv"
    live.write_text(_FIXTURE_TSV, encoding="utf-8")

    proc, _argv = _run_update(tmp_path, _rows_tsv(2000), IP2ASN_DATA_DIR=str(data), IP2ASN_MAX_BYTES="4096")

    assert proc.returncode != 0
    assert "exceeds 4096 bytes" in proc.stderr
    assert live.read_text(encoding="utf-8") == _FIXTURE_TSV
    assert sorted(p.name for p in data.iterdir()) == ["ip2asn-v4.tsv"]


def test_update_script_rejects_a_malformed_size_cap(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    proc, argv = _run_update(tmp_path, _rows_tsv(20), IP2ASN_DATA_DIR=str(data), IP2ASN_MAX_BYTES="20M")

    assert proc.returncode != 0
    assert "IP2ASN_MAX_BYTES" in proc.stderr
    assert argv == []


def test_update_script_installs_where_the_bot_reads_the_database(tmp_path: Path) -> None:
    custom = tmp_path / "custom-dir"
    custom.mkdir()
    db_path = custom / "asn.tsv"
    table = _rows_tsv(20)

    proc, _argv = _run_update(tmp_path, table, IP2ASN_DB_PATH=str(db_path))

    assert proc.returncode == 0, proc.stderr
    assert db_path.read_bytes() == table
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o644
    assert sorted(p.name for p in custom.iterdir()) == ["asn.tsv"]


# --- the path comes from Settings (IP2ASN_DB_PATH in config/settings.py) ------


def test_a_configured_path_wins_over_the_environment(tmp_path, monkeypatch) -> None:
    good = tmp_path / "configured.tsv"
    good.write_text("1.0.0.0\t1.0.0.255\t13335\tUS\tCLOUDFLARENET\n", encoding="utf-8")
    monkeypatch.setenv("IP2ASN_DB_PATH", str(tmp_path / "env-path-missing.tsv"))
    ip_asn.reset_cache()
    try:
        assert ip_asn.normalize_ip("1.0.0.7") == "1.0.0.0/24"  # env path: missing -> /24
        ip_asn.configure(good)
        assert ip_asn.normalize_ip("1.0.0.7") == "AS13335"
        ip_asn.configure(None)
        assert ip_asn.normalize_ip("1.0.0.7") == "1.0.0.0/24"  # back on the env path
    finally:
        ip_asn.configure(None)
        ip_asn.reset_cache()


def test_settings_carry_the_path_and_never_refuse_it(monkeypatch, tmp_path, caplog) -> None:
    from config.settings import IP2ASN_DB_PATH_DEFAULT, load_settings

    for key, value in {
        "BOT_TOKEN": "token", "ADMIN_IDS": "1", "DB_PATH": str(tmp_path / "vpn.db"),
        "XRAY_PUBLIC_HOST": "vpn.example.com", "XRAY_REALITY_PUBLIC_KEY": "public",
        "XRAY_SNI": "example.com", "XRAY_SHORT_ID": "abcd",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("IP2ASN_DB_PATH", raising=False)
    assert load_settings().ip2asn_db_path == IP2ASN_DB_PATH_DEFAULT
    monkeypatch.setenv("IP2ASN_DB_PATH", "/srv/geo/ip2asn.tsv")
    assert str(load_settings().ip2asn_db_path) == "/srv/geo/ip2asn.tsv"
    monkeypatch.setenv("IP2ASN_DB_PATH", "/srv/geo\x07.tsv")
    with caplog.at_level("WARNING"):
        assert load_settings().ip2asn_db_path == IP2ASN_DB_PATH_DEFAULT
    assert any("IP2ASN_DB_PATH" in r.getMessage() for r in caplog.records)


def test_the_bot_configures_the_adapter_from_settings() -> None:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "bot" / "app.py").read_text(encoding="utf-8")
    assert "ip_asn.configure(settings.ip2asn_db_path)" in text
