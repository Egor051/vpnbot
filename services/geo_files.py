"""geoip.dat and geosite.dat: what is in them, and small ones made of a few of their categories
(docs/geo-files.md).

The full files weigh about 27 MB, the categories a routing profile names a few hundred KB. The
files are protobuf (``GeoIPList`` / ``GeoSiteList`` of Xray)::

    file      = entry*            entry  = 0A <length> body
    body      = 0A <length> CODE  record*
    record    = 12 <length> (geosite: 08 <type> 12 <length> value attributes*,
                             geoip:   0A <length> address 10 <prefix>)

An entry is copied byte for byte, so nothing of an original is changed or lost, and the
categories of the admin's own are written after them. Everything here reads and writes in blocks:
no file is ever in memory. Blocking — the callers run it in a thread. No network, no database.

These files are for the people's apps. The geodata of the servers' own Xray is another matter
(services/core_update.py).
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO

GEOIP, GEOSITE = GEO_KINDS = ("geoip", "geosite")
FILE_NAMES = {GEOIP: "geoip.dat", GEOSITE: "geosite.dat"}

BLOCK = 256 * 1024
CODE_MAX = 64
CATEGORIES_MAX = 20_000
# One record: a domain or a network. A regexp of the originals takes a few hundred bytes.
RECORD_MAX = 4096
_SEARCH_BLOCK = 1024 * 1024

# Domain.Type of the format.
KEYWORD, REGEXP, DOMAIN, FULL = 0, 1, 2, 3
TYPES = {"keyword": KEYWORD, "regexp": REGEXP, "domain": DOMAIN, "full": FULL}


class GeoFormatError(ValueError):
    """The file is not one of these: cut off, damaged or something else."""


@dataclass(frozen=True, slots=True)
class Span:
    """One category in its file: the entry is ``[start, end)``, its body begins at *body*."""

    code: str
    start: int
    body: int
    end: int


@dataclass(frozen=True, slots=True)
class Built:
    """A file made by :func:`build`: its name in the folder, and how many records each category has."""

    name: str
    size: int
    sha256: str
    categories: Mapping[str, int]


# ── reading ──────────────────────────────────────────────────────────────────


def _varint(fh: IO[bytes]) -> int:
    value = shift = 0
    while shift < 64:
        byte = fh.read(1)
        if not byte:
            raise GeoFormatError("cut off")
        value |= (byte[0] & 0x7F) << shift
        if not byte[0] & 0x80:
            return value
        shift += 7
    raise GeoFormatError("a number too long")


def categories(path: Path) -> dict[str, Span]:
    """Every category of the file by its name in lower case. Reads the heads only."""
    found: dict[str, Span] = {}
    size = path.stat().st_size
    with path.open("rb", buffering=512) as fh:
        start = 0
        while start < size:
            if fh.read(1) != b"\x0a":
                raise GeoFormatError(f"no entry at {start}")
            length = _varint(fh)
            body = fh.tell()
            if body + length > size:
                raise GeoFormatError("cut off")
            if fh.read(1) != b"\x0a" or not 1 <= (named := _varint(fh)) <= CODE_MAX or fh.tell() + named > body + length:
                raise GeoFormatError(f"an entry without a name at {start}")
            try:
                code = fh.read(named).decode("ascii").lower()
            except UnicodeDecodeError:
                raise GeoFormatError(f"a name that is not ASCII at {start}") from None
            # Xray takes the first of two entries with one name.
            found.setdefault(code, Span(code, start, body, body + length))
            if len(found) > CATEGORIES_MAX:
                raise GeoFormatError("too many categories")
            start = body + length
            fh.seek(start)
    if not found:
        raise GeoFormatError("no category")
    return found


def _split(data: bytes, pos: int) -> tuple[int, int]:
    """The number at *pos* and where it ends; -1: it goes on past the end of *data*."""
    value = shift = 0
    while pos < len(data):
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            raise GeoFormatError("a number too long")
    return -1, pos


def _fields(data: bytes) -> Iterator[tuple[int, int | bytes]]:
    """The fields of one small message."""
    pos = 0
    while pos < len(data):
        tag, pos = _split(data, pos)
        value, pos = _split(data, pos)
        if tag < 0 or value < 0:
            raise GeoFormatError("cut off")
        if tag & 7 == 0:
            yield tag >> 3, value
        elif tag & 7 == 2:
            if pos + value > len(data):
                raise GeoFormatError("cut off")
            yield tag >> 3, data[pos:pos + value]
            pos += value
        else:
            raise GeoFormatError("an unknown field")


def records(path: Path, span: Span) -> Iterator[bytes]:
    """The records of a category, one after another."""
    with path.open("rb") as fh:
        fh.seek(span.body)
        left, data, pos = span.end - span.body, b"", 0
        while left or pos < len(data):
            if len(data) - pos < RECORD_MAX + 20 and left:
                block = fh.read(min(BLOCK, left))
                if not block:
                    raise GeoFormatError("cut off")
                left -= len(block)
                data, pos = data[pos:] + block, 0
            tag, at = _split(data, pos)
            value, at = _split(data, at)
            if tag < 0 or value < 0:
                raise GeoFormatError("cut off")
            if tag & 7 == 0:
                pos = at
                continue
            if tag & 7 != 2 or at + value > len(data):
                raise GeoFormatError("a record too long or cut off")
            if tag >> 3 == 2:
                yield data[at:at + value]
            pos = at + value


@dataclass(frozen=True, slots=True)
class Domain:
    kind: int
    value: str
    attributes: tuple[str, ...]


def domains(path: Path, span: Span) -> Iterator[Domain]:
    """The records of a geosite category."""
    for record in records(path, span):
        kind, value = KEYWORD, ""
        attributes: tuple[str, ...] = ()
        for number, field in _fields(record):
            if number == 1 and isinstance(field, int):
                kind = field
            elif number == 2 and isinstance(field, bytes):
                value = field.decode("utf-8", errors="replace")
            elif number == 3 and isinstance(field, bytes):
                attributes += tuple(key.decode("utf-8", errors="replace").lower()
                                    for n, key in _fields(field) if n == 1 and isinstance(key, bytes))
        yield Domain(kind, value, attributes)


# ── searching ────────────────────────────────────────────────────────────────


def _search(path: Path, needles: Sequence[bytes], start: int, end: int) -> Iterator[int]:
    """Where any of *needles* stands in ``[start, end)`` of the file."""
    overlap = max(map(len, needles)) - 1
    with path.open("rb") as fh:
        fh.seek(start)
        base, tail = start, b""
        while base + len(tail) < end:
            block = tail + fh.read(min(_SEARCH_BLOCK, end - base - len(tail)))
            if len(block) == len(tail):
                raise GeoFormatError("cut off")
            for needle in needles:
                at = block.find(needle)
                while at >= 0:
                    yield base + at
                    at = block.find(needle, at + 1)
            tail = block[len(block) - overlap:] if overlap else b""
            base += len(block) - len(tail)


def suffixes(name: str) -> list[str]:
    """``a.b.c`` → ``a.b.c``, ``b.c``, ``c``: what a rule for a domain may say to take it in."""
    parts = name.split(".")
    return [".".join(parts[i:]) for i in range(len(parts))]


def _message(number: int, data: bytes) -> bytes:
    return bytes([number << 3 | 2]) + _number(len(data)) + data


def _number(value: int) -> bytes:
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def _networks(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> list[bytes]:
    """The records of every network that can hold *address*."""
    bits = address.max_prefixlen
    return [_ip_record(ipaddress.ip_network((address, prefix), strict=False)) for prefix in range(1, bits + 1)]


def with_ip(path: Path, spans: Iterable[Span], address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> list[str]:
    """Which of *spans* (categories of geoip.dat) hold *address*."""
    needles = _networks(address)
    ordered = sorted(spans, key=lambda span: span.start)
    if not ordered:
        return []
    found = set()
    at = 0
    for offset in sorted(_search(path, needles, ordered[0].start, ordered[-1].end)):
        while at < len(ordered) and ordered[at].end <= offset:
            at += 1
        if at < len(ordered) and ordered[at].body <= offset:
            found.add(ordered[at].code)
    return [span.code for span in ordered if span.code in found]


def with_domain(path: Path, spans: Iterable[Span], name: str) -> list[str]:
    """Which of *spans* (categories of geosite.dat) name the domain or one it belongs to. Keywords
    and regexps are not looked at here (:func:`domains` has them)."""
    needles = [b"\x08\x02" + _message(2, suffix.encode()) for suffix in suffixes(name)]
    needles.append(b"\x08\x03" + _message(2, name.encode()))
    ordered = sorted(spans, key=lambda span: span.start)
    if not ordered:
        return []
    found = set()
    at = 0
    for offset in sorted(_search(path, needles, ordered[0].start, ordered[-1].end)):
        while at < len(ordered) and ordered[at].end <= offset:
            at += 1
        if at < len(ordered) and ordered[at].body <= offset:
            found.add(ordered[at].code)
    return [span.code for span in ordered if span.code in found]


# ── writing ──────────────────────────────────────────────────────────────────


def _ip_record(network: ipaddress.IPv4Network | ipaddress.IPv6Network) -> bytes:
    prefix = b"\x10" + _number(network.prefixlen) if network.prefixlen else b""
    return _message(2, _message(1, network.network_address.packed) + prefix)


def own_record(kind: str, entry: str) -> bytes:
    """One entry of the admin's (``domain:example.com``, ``192.0.2.0/24``) as a record of the format."""
    if kind == GEOIP:
        return _ip_record(ipaddress.ip_network(entry, strict=False))
    prefix, _, value = entry.partition(":")
    number = TYPES[prefix]
    return _message(2, (b"\x08" + _number(number) if number else b"") + _message(2, value.encode("utf-8")))


class _Out:
    """The file being written: its size and its digest."""

    def __init__(self, fh: IO[bytes]) -> None:
        self.fh = fh
        self.size = 0
        self.digest = hashlib.sha256()

    def write(self, data: bytes) -> None:
        self.fh.write(data)
        self.size += len(data)
        self.digest.update(data)


def _copy(source: IO[bytes], span: Span, out: _Out) -> None:
    source.seek(span.start)
    left = span.end - span.start
    while left:
        block = source.read(min(BLOCK, left))
        if not block:
            raise GeoFormatError("cut off")
        out.write(block)
        left -= len(block)


def build(folder: Path, kind: str, source: Path, spans: Iterable[Span], own: Mapping[str, Sequence[str]]) -> Built:
    """Write a file of the categories *spans* of *source* and of *own* (name → entries) into *folder*,
    under a name made of its digest: the same content is the same file. Nothing else there is
    touched, and a failure leaves nothing behind."""
    counts: dict[str, int] = {}
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=f".{kind}-")
    try:
        with os.fdopen(fd, "wb") as fh, source.open("rb") as src:
            out = _Out(fh)
            for span in sorted(spans, key=lambda span: span.code):
                _copy(src, span, out)
                counts[span.code] = sum(1 for _ in records(source, span))
            for code, entries in sorted(own.items()):
                body = b"".join([_message(1, code.upper().encode("ascii")), *(own_record(kind, entry) for entry in entries)])
                out.write(_message(1, body))
                counts[code] = len(entries)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        digest = out.digest.hexdigest()
        name = f"{kind}-{digest[:20]}.dat"
        os.replace(tmp, folder / name)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise
    return Built(name, out.size, digest, counts)


# ── what a rule of a profile names ───────────────────────────────────────────

_CATEGORY_RE = re.compile(r"^(geosite|geoip):!?([^@]+)(?:@.*)?$", re.IGNORECASE)


def category_of(entry: str) -> tuple[str, str] | None:
    """``geosite:category-ru@ads`` → (geosite, category-ru); None for an entry that names none."""
    match = _CATEGORY_RE.match(entry)
    return (match.group(1).lower(), match.group(2).lower()) if match is not None else None
