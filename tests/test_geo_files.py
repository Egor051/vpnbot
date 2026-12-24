"""geoip.dat and geosite.dat: reading, cutting down, searching (services/geo_files.py), the rule that
takes a site (services/geo_lookup.py) and a profile with our addresses (services/geo_serving.py)."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import tracemalloc
from pathlib import Path
from typing import Any

import pytest
from geo_fakes import SITES, geo_file, originals, write_original

from services import geo_files as gf
from services import routing_profiles as rp
from services.geo_lookup import Geo, Taken, by_address, by_name, categories_with
from services.geo_serving import (
    MANIFEST,
    SERVED,
    ServedFile,
    Serving,
    base_url,
    dressed,
    read_serving,
    undressed,
    write_serving,
)
from services.routing_profiles import RoutingError

SECRET = "s" * 22
BASE = base_url("sub.example.net", 8443, SECRET)


def _ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    return ipaddress.ip_address(text)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return write_original(tmp_path / "original", originals())


# ── the format ───────────────────────────────────────────────────────────────


def test_the_format_is_xrays(tmp_path: Path) -> None:
    """Bytes written by hand after the .proto files, not by our own writer."""
    path = tmp_path / "geosite.dat"
    path.write_bytes(bytes.fromhex("0a19") + b"\x0a\x02RU" + bytes.fromhex("120b0802") + b"\x12\x07ya.test" + b"\x12\x06\x12\x04word")
    spans = gf.categories(path)
    assert [(d.kind, d.value) for d in gf.domains(path, spans["ru"])] == [(gf.DOMAIN, "ya.test"), (gf.KEYWORD, "word")]
    assert gf.own_record(gf.GEOIP, "192.0.2.0/24") == bytes.fromhex("12080a04c00002001018")
    assert gf.own_record(gf.GEOSITE, "full:a.test") == b"\x12\x0a\x08\x03\x12\x06a.test"


def test_a_small_file_has_the_same_bytes_of_the_wanted_categories(folder: Path, tmp_path: Path) -> None:
    source = folder / "geosite.dat"
    spans = gf.categories(source)
    assert list(spans) == list(SITES)
    made = gf.build(tmp_path, gf.GEOSITE, source, [spans["private"], spans["category-ru"]], {"my-direct": ["domain:example.com", "keyword:abc"]})
    data = (tmp_path / made.name).read_bytes()
    assert (made.size, made.sha256) == (len(data), hashlib.sha256(data).hexdigest())
    assert made.categories == {"category-ru": 3, "private": 1, "my-direct": 2}
    assert data == geo_file(gf.GEOSITE, {code: SITES[code] for code in ("category-ru", "private")} | {
        "my-direct": ["domain:example.com", "keyword:abc"]})
    assert source.read_bytes() == originals()["geosite.dat"], "the original is never written"
    again = gf.build(tmp_path, gf.GEOSITE, source, [spans["category-ru"], spans["private"]], {"my-direct": ["domain:example.com", "keyword:abc"]})
    assert again == made, "the same content is the same file, whatever the order"
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == [made.name], "nothing half-written is left"


@pytest.mark.parametrize("damage", [
    pytest.param(lambda data: b"", id="empty"), pytest.param(lambda data: data[:-3], id="cut_off"),
    pytest.param(lambda data: b"<html>" + data, id="something_else"), pytest.param(lambda data: data + b"\x0a", id="a_tail"),
    pytest.param(lambda data: b"\x0a\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x01", id="a_length_without_end"),
])
def test_a_damaged_original_is_refused(tmp_path: Path, damage: Any) -> None:
    path = tmp_path / "geosite.dat"
    path.write_bytes(damage(originals()["geosite.dat"]))
    with pytest.raises(gf.GeoFormatError):
        gf.categories(path)


def test_a_failed_build_leaves_nothing_behind(folder: Path, tmp_path: Path) -> None:
    span = gf.categories(folder / "geosite.dat")["private"]
    broken = gf.Span("private", span.start, span.body, span.end + 10_000)
    with pytest.raises(gf.GeoFormatError):
        gf.build(tmp_path, gf.GEOSITE, folder / "geosite.dat", [broken], {})
    assert [p for p in tmp_path.iterdir() if p.is_file()] == []


def test_a_big_original_is_read_in_blocks(tmp_path: Path) -> None:
    """A category of 8 MB: far more than the memory that reading, copying and searching it takes."""
    source, record = tmp_path / "geosite.dat", b"\x12\x44\x08\x02\x12\x40" + b"x" * 64
    count = 120_000
    body = b"\x0a\x03BIG"
    length = len(body) + count * len(record)
    with source.open("wb") as fh:
        fh.write(b"\x0a" + gf._number(length) + body)
        for _ in range(count // 1000):
            fh.write(record * 1000)
        fh.write(geo_file(gf.GEOSITE, {"small": ["domain:example.com"]}))
    tracemalloc.start()
    try:
        spans = gf.categories(source)
        made = gf.build(tmp_path, gf.GEOSITE, source, spans.values(), {})
        found = gf.with_domain(source, spans.values(), "a.example.com")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert made.size == source.stat().st_size > 8_000_000 and made.categories == {"big": count, "small": 1}
    assert found == ["small"]
    assert peak < 4 * 1024 * 1024


# ── which rule takes it ──────────────────────────────────────────────────────


@pytest.fixture
def geo(tmp_path: Path) -> Geo:
    folder = write_original(tmp_path / "o", originals(SITES | {"marked": ["domain:a.test@cn", "domain:b.test"]}))
    paths = {kind: folder / name for kind, name in gf.FILE_NAMES.items()}
    return Geo({kind: (path, gf.categories(path)) for kind, path in paths.items()},
               {gf.GEOSITE: {"my-direct": ["domain:mine.test"]}, gf.GEOIP: {"my-direct": ["203.0.113.7"]}})


@pytest.mark.parametrize(("name", "entry", "taken"), [
    ("shop.example.ru", "geosite:category-ru", True), ("ru.example.de", "geosite:category-ru", False),
    ("www.example.com", "geosite:category-ru", True), ("a.www.example.com", "geosite:category-ru", False),
    ("cdn12.example.org", "geosite:category-ru", True), ("x.adserver.test", "geosite:ads", True),
    ("a.test", "geosite:marked@cn", True), ("b.test", "geosite:marked@cn", False), ("b.test", "geosite:marked@!cn", True),
    ("x.mine.test", "geosite:my-direct", True), ("a.example.com", "domain:example.com", True),
    ("notexample.com", "domain:example.com", False), ("a.example.com", "full:example.com", False),
    ("myads.test", "keyword:ads", True), ("a1.test", "regexp:^a[0-9]", True), ("a.test", "geosite:nowhere", False),
])
def test_a_site_is_taken_as_xray_takes_it(geo: Geo, name: str, entry: str, taken: bool) -> None:
    data = {"DirectSites": [entry]}
    assert by_name(data, name, geo) == (Taken("direct", entry) if taken else None)


@pytest.mark.parametrize(("address", "entry", "taken"), [
    ("192.0.2.77", "geoip:ru", True), ("192.0.3.1", "geoip:ru", False), ("2001:db8:1::5", "geoip:ru", True),
    ("192.0.2.77", "geoip:!ru", False), ("198.51.100.1", "geoip:!ru", True), ("203.0.113.7", "geoip:my-direct", True),
    ("192.0.2.77", "192.0.2.64/26", True), ("192.0.2.1", "192.0.2.64/26", False),
])
def test_an_address_is_taken_by_its_network(geo: Geo, address: str, entry: str, taken: bool) -> None:
    assert by_address({"BlockIp": [entry]}, _ip(address), geo) == (Taken("block", entry) if taken else None)


def test_the_order_of_the_profile_decides(geo: Geo) -> None:
    data = {"BlockSites": ["domain:example.ru"], "DirectSites": ["geosite:category-ru"], "RouteOrder": "direct-block-proxy"}
    assert by_name(data, "a.example.ru", geo) == Taken("direct", "geosite:category-ru")
    assert by_name(data | {"RouteOrder": "block-direct-proxy"}, "a.example.ru", geo) == Taken("block", "domain:example.ru")


def test_the_categories_that_name_a_target(geo: Geo) -> None:
    assert categories_with("x.mine.test", geo) == ("geosite:my-direct",)
    assert categories_with("a.b.example.ru", geo) == ("geosite:category-ru",)
    assert categories_with(_ip("10.1.2.3"), geo) == ("geoip:private",)
    assert categories_with(_ip("8.8.8.8"), geo) == ()


# ── a profile with our addresses ─────────────────────────────────────────────


def _serving(**changed: Any) -> Serving:
    files = {kind: ServedFile(f"{kind}-{'a' * 20}.dat", 5, "b" * 64, dict.fromkeys(codes, 1)) for kind, codes in {
        "geoip": ("ru", "private"), "geosite": ("category-ru", "private", "category-ntp")}.items()}
    return Serving(**({"on": True, "secret": SECRET, "changed_at": 500, "original": "202612010101", "built_at": 1, "files": files} | changed))


def test_a_profile_names_our_files_only_when_they_have_all_it_needs() -> None:
    ours = dressed(rp.STARTER, _serving(), BASE)
    assert ours["Geoipurl"] == f"https://sub.example.net:8443/geo/{SECRET}/geoip.dat" and ours["LastUpdated"] == "500"
    assert {k: v for k, v in ours.items() if k not in ("Geoipurl", "Geositeurl", "LastUpdated")} == {
        k: v for k, v in rp.STARTER.items() if k not in ("Geoipurl", "Geositeurl", "LastUpdated")}
    assert undressed(ours) == dict(rp.STARTER) | {"LastUpdated": "500"}, "sent back by an app: GitHub's again"
    other = rp.changed(rp.STARTER, DirectSites=["geosite:youtube"])
    for data, serving, base in ((other, _serving(), BASE), (rp.STARTER, _serving(on=False), BASE), (rp.STARTER, _serving(), None)):
        assert dressed(data, serving, base)["Geoipurl"] == rp.STARTER["Geoipurl"]
    assert dressed(rp.STARTER, None, BASE) is rp.STARTER, "nothing was ever built: as it always was"
    assert dressed(rp.changed(rp.STARTER, LastUpdated="900"), _serving(), BASE)["LastUpdated"] == "900"


def test_an_own_category_is_never_sent_without_our_files() -> None:
    data = rp.changed(rp.STARTER, DirectSites=["geosite:my-direct"])
    for serving in (None, _serving(), _serving(on=False)):
        with pytest.raises(RoutingError):
            dressed(data, serving, BASE)
    assert "my-direct" not in json.dumps(rp.v2raytun_object(rp.changed(data, DirectIp=["geoip:my-direct", "geoip:ru"])))


def test_what_stands_is_read_back_or_not_at_all(tmp_path: Path) -> None:
    serving = _serving()
    write_serving(tmp_path, serving)
    assert read_serving(tmp_path) is None, "a file it names is not there"
    (tmp_path / SERVED).mkdir()
    for file in serving.files.values():
        (tmp_path / SERVED / file.name).write_bytes(b"12345")
    assert read_serving(tmp_path) == serving
    raw = json.loads((tmp_path / MANIFEST).read_text())
    for damaged in ("{", "[]", json.dumps(raw | {"secret": "../../x"}), json.dumps(raw | {"files": {}}),
                    json.dumps(raw | {"files": raw["files"] | {"geoip": raw["files"]["geoip"] | {"name": "../../etc/passwd"}}})):
        (tmp_path / MANIFEST).write_text(damaged)
        assert read_serving(tmp_path) is None


