"""IPv4 → ASN / subnet normalization backed by the iptoasn database.

The anomaly detector counts *distinct networks* per key rather than distinct raw
IPs, so that a single mobile client whose carrier rotates its address (many IPs
inside one ASN) or who switches between mobile data and home Wi-Fi does not look
like key sharing. Each IP is collapsed to ``AS<asn>`` when the ASN is known, or
to its ``/24`` otherwise.

The ASN table is the iptoasn ``ip2asn-v4.tsv`` dump (tab-separated
``range_start range_end asn country description``), refreshed out-of-process by a
systemd timer (see ``deploy/update-ip2asn.sh``). It is loaded lazily and cached
in memory; lookups are a local ``bisect`` over the sorted ranges, so the
detector's hot path makes no network or blocking calls. The cache reloads
automatically when the file's ``(mtime, size)`` changes, so the daily refresh is
picked up without restarting the bot.

The table is IPv4-only. An IPv4-mapped IPv6 address (``::ffff:a.b.c.d``, as a
dual-stack listener logs it) is read as its IPv4 address. Any other IPv6 address
collapses to its ``/64`` — the prefix one subscriber line gets, inside which the
client rotates temporary addresses — so those do not count as many networks.
Unparseable junk that leaks in from logs is passed through unchanged.

The first load and every reload after the daily refresh parse the whole dump
(hundreds of thousands of rows): :func:`refresh` does that work, and the anomaly
detector runs it in a worker thread before each scan, so the lookups that follow
find the table loaded. A lookup never waits for a load running in another
thread: it answers from the table it already has.
"""

from __future__ import annotations

import bisect
import ipaddress
import logging
import os
import sys
import threading
from typing import Final, NamedTuple

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH: Final = "/opt/vpn-service/data/ip2asn-v4.tsv"
_DB_PATH_ENV: Final = "IP2ASN_DB_PATH"


class _Snapshot(NamedTuple):
    """One loaded database: ``(start_int, end_int, asn)`` ranges sorted by start,
    a parallel list of just the starts for bisect, and one of the country codes
    (the fourth column, interned). Replaced whole, never mutated, so a lookup that
    holds one sees a consistent table, starts and countries."""

    signature: tuple[int, int] | None
    table: list[tuple[int, int, int]]
    starts: list[int]
    countries: list[str]


_EMPTY: Final = _Snapshot(None, [], [], [])

# The current snapshot (None: nothing loaded yet), swapped whole and read without
# a lock. _LOCK keeps two threads from parsing the file at once.
_LOCK = threading.Lock()
_STATE: _Snapshot | None = None
_MISSING_LOGGED = False
# The path Settings.ip2asn_db_path names, set by the bot at start-up (configure).
# None: not configured — a script or a test — so IP2ASN_DB_PATH, then the default.
_CONFIGURED_PATH: str | None = None


def configure(path: str | os.PathLike[str] | None) -> None:
    """Read the database from *path* (``Settings.ip2asn_db_path``) from now on.

    A different path drops the loaded table, so the next lookup loads the new one.
    ``None`` goes back to the environment / default.
    """
    global _CONFIGURED_PATH, _STATE, _MISSING_LOGGED
    new = None if path is None else os.fspath(path)
    with _LOCK:
        if new != _CONFIGURED_PATH:
            _CONFIGURED_PATH = new
            _STATE = None
            _MISSING_LOGGED = False


def _db_path() -> str:
    if _CONFIGURED_PATH is not None:
        return _CONFIGURED_PATH
    return os.environ.get(_DB_PATH_ENV, DEFAULT_DB_PATH)


def _load_rows(path: str) -> list[tuple[int, int, int, str]]:
    """Parse the iptoasn TSV into ``(start_int, end_int, asn, country)`` ranges, sorted.

    Malformed lines (wrong field count, unparseable IP/ASN, inverted range) are
    skipped defensively so a single bad row never breaks normalization.
    """
    rows: list[tuple[int, int, int, str]] = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            try:
                start = int(ipaddress.IPv4Address(parts[0]))
                end = int(ipaddress.IPv4Address(parts[1]))
                asn = int(parts[2])
            except ValueError:
                continue
            if end < start:
                continue
            country = parts[3].strip().upper() if len(parts) > 3 else ""
            rows.append((start, end, asn, sys.intern(country if len(country) == 2 else "")))
    rows.sort(key=lambda row: row[0])
    return rows


def _snapshot(*, wait: bool) -> _Snapshot:
    """The loaded database, (re)loading it first when the file changed.

    With ``wait=False`` (a lookup) a load already running in another thread is not
    waited for: the snapshot loaded before it is returned.
    """
    global _STATE, _MISSING_LOGGED
    path = _db_path()
    try:
        stat = os.stat(path)
    except OSError:
        if not _MISSING_LOGGED:
            logger.warning(
                "IP-to-ASN database not found at %s; falling back to /24 "
                "networks for anomaly normalization",
                path,
            )
            _MISSING_LOGGED = True
        _STATE = None
        return _EMPTY
    signature = (stat.st_mtime_ns, stat.st_size)
    state = _STATE
    if state is not None and state.signature == signature:
        return state
    if not _LOCK.acquire(blocking=wait):
        return state if state is not None else _EMPTY
    try:
        state = _STATE
        if state is not None and state.signature == signature:
            return state
        rows = _load_rows(path)
        table = [(start, end, asn) for start, end, asn, _ in rows]
        state = _Snapshot(signature, table, [row[0] for row in table], [row[3] for row in rows])
        _STATE = state
        _MISSING_LOGGED = False
    finally:
        _LOCK.release()
    logger.info("Loaded %d IP-to-ASN ranges from %s", len(state.table), path)
    return state


def refresh() -> int:
    """Load the database now if it changed (or was never loaded); the number of ranges.

    Blocking file work: call it from a worker thread (``asyncio.to_thread``).
    """
    return len(_snapshot(wait=True).table)


def _ipv4_int(ip: str) -> int | None:
    """The IPv4 address of ``ip`` (an IPv4-mapped IPv6 one included) as an int."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is None:
            return None
        return int(addr.ipv4_mapped)
    return int(addr)


def _covering_range(ip: str) -> tuple[_Snapshot, int] | None:
    """The snapshot and the index of the range covering ``ip``, when there is one."""
    ip_int = _ipv4_int(ip)
    if ip_int is None:
        return None
    state = _snapshot(wait=False)
    if not state.table:
        return None
    idx = bisect.bisect_right(state.starts, ip_int) - 1
    if idx < 0:
        return None
    start, end, _asn = state.table[idx]
    if not start <= ip_int <= end:
        return None
    return state, idx


def lookup_asn(ip: str) -> int | None:
    """Return the ASN announcing ``ip``, or ``None`` when it cannot be resolved.

    ``None`` is returned for unparseable input or IPv6 (other than IPv4-mapped),
    for an IP not covered by the database, or when the covering range is unrouted
    (iptoasn ASN 0).
    """
    found = _covering_range(ip)
    if found is None:
        return None
    state, idx = found
    asn = state.table[idx][2]
    return asn if asn != 0 else None


def lookup_country(ip: str) -> str | None:
    """The ISO country code (``RU``, ``DE``, …) of the range covering ``ip``, or None
    (not IPv4, not covered, no code in the database, no database)."""
    found = _covering_range(ip)
    if found is None:
        return None
    state, idx = found
    country = state.countries[idx] if idx < len(state.countries) else ""
    return country or None


def normalize_ip(ip: str) -> str:
    """Collapse an address to ``AS<asn>`` or, failing that, its ``/24`` (IPv4) or ``/64`` (IPv6).

    An IPv4-mapped IPv6 address is normalized as its IPv4 address. Unparseable
    input is returned unchanged.
    """
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is None:
            # From the integer: a scoped literal (fe80::1%eth0) parses, but its
            # "%zone" text does not make a network.
            return str(ipaddress.IPv6Network((int(addr), 64), strict=False))
        addr = addr.ipv4_mapped
    asn = lookup_asn(str(addr))
    if asn is not None:
        return f"AS{asn}"
    return str(ipaddress.ip_network(f"{addr}/24", strict=False))


def reset_cache() -> None:
    """Drop the in-memory ASN table so the next lookup reloads from disk.

    Primarily a test hook (to switch between fixture databases); also usable to
    force a reload after an out-of-band database swap.
    """
    global _STATE, _MISSING_LOGGED
    with _LOCK:
        _STATE = None
        _MISSING_LOGGED = False
