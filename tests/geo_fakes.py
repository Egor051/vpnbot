"""Small geoip.dat and geosite.dat files, and a GitHub on the loopback that gives them out."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

from services.geo_files import FILE_NAMES, GEOIP, GEOSITE, own_record

OLD, NEW, NEXT = "202612010101", "202612080101", "202612150101"
SITES = {
    "category-ru": ["domain:ru", "full:www.example.com", "regexp:^cdn[0-9]+\\.example\\.org$"],
    "private": ["domain:lan"], "category-ntp": ["domain:pool.example.net"], "ads": ["keyword:adserv"],
}
NETS = {"ru": ["192.0.2.0/24", "2001:db8:1::/48"], "private": ["10.0.0.0/8"], "de": ["198.51.100.0/24"]}


def _field(number: int, data: bytes) -> bytes:
    size = len(data)
    head = bytes([size]) if size < 128 else bytes([size & 0x7F | 0x80, size >> 7])
    return bytes([number << 3 | 2]) + head + data


def geo_file(kind: str, categories: Mapping[str, Sequence[str]]) -> bytes:
    """The bytes of a file; an entry ``domain:x@cn`` has the attribute ``cn``."""
    out = b""
    for code, entries in categories.items():
        body = _field(1, code.upper().encode())
        for entry in entries:
            plain, _, attribute = entry.partition("@")
            record = own_record(kind, plain)
            if attribute:
                record = _field(2, record[2:] + _field(3, _field(1, attribute.encode()) + b"\x10\x01"))
            body += record
        out += _field(1, body)
    return out


def originals(sites: Mapping[str, Sequence[str]] = SITES, nets: Mapping[str, Sequence[str]] = NETS) -> dict[str, bytes]:
    return {FILE_NAMES[GEOIP]: geo_file(GEOIP, nets), FILE_NAMES[GEOSITE]: geo_file(GEOSITE, sites)}


def write_original(folder: Path, files: Mapping[str, bytes]) -> Path:
    folder.mkdir(parents=True)
    for name, data in files.items():
        (folder / name).write_bytes(data)
    return folder


class Releases:
    """The releases page of the source: :attr:`latest`, and what each release holds."""

    def __init__(self) -> None:
        self.latest = OLD
        self.files: dict[str, dict[str, bytes]] = {OLD: originals()}
        # What is published as the digest instead of the true one.
        self.digests: dict[str, str] = {}
        self.asked: list[str] = []
        self.down = False
        self._server: TestServer | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_get("/releases/latest/download/{name}", self._latest)
        app.router.add_get("/releases/download/{tag}/{name}", self._file)
        self._server = TestServer(app, host="127.0.0.1")
        await self._server.start_server()
        return str(self._server.make_url("/releases"))

    async def stop(self) -> None:
        if self._server is not None:
            await self._server.close()

    async def _latest(self, request: web.Request) -> web.Response:
        if self.down:
            return web.Response(status=503)
        return web.Response(status=302, headers={"Location": f"/x/releases/download/{self.latest}/{request.match_info['name']}"})

    async def _file(self, request: web.Request) -> web.Response:
        tag, name = request.match_info["tag"], request.match_info["name"]
        self.asked.append(f"{tag}/{name}")
        data = self.files[tag].get(name.removesuffix(".sha256sum"))
        if data is None:
            return web.Response(status=404)
        if name.endswith(".sha256sum"):
            digest = self.digests.get(name.removesuffix(".sha256sum"), hashlib.sha256(data).hexdigest())
            return web.Response(text=f"{digest}  {name.removesuffix('.sha256sum')}\n")
        return web.Response(body=data)
