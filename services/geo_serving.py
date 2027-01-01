"""What of the geo files is given to the people's apps right now (docs/geo-files.md).

The bot builds the small files into ``<root>/served`` and says in ``<root>/serving.json`` which of
them stand under the public address. The subscription endpoint reads only that: one file, replaced
at once, so it names files that are there or the former ones — never half a change. While the bot's
own files cannot be given (switched off, not built yet, a category missing) a profile keeps the links
it has, GitHub's.

The categories of the admin's own are read here too: a config that must work before an app has the files has
their entries in it (:func:`own_written`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from services.document_text import digest
from services.geo_files import FILE_NAMES, GEO_KINDS, GEOIP, GEOSITE, category_of
from services.routing_profiles import (
    GEO_IP,
    GEO_SITE,
    HEADER_MAX,
    LAST_UPDATED,
    LISTS,
    OWN_PREFIX,
    RoutingError,
    changed,
    happ_value,
    is_own,
)

logger = logging.getLogger(__name__)

# Root-owned and outside the bot's data folder: that one belongs to the user the endpoint runs as,
# and a root process must not write where another user can put a link. The files are public data.
GEO_ROOT = Path("/var/lib/vpn-bot-geo")
MANIFEST = "serving.json"
SERVED = "served"
ORIGINALS = "originals"
_MANIFEST_MAX = 256 * 1024
_NAME_RE = re.compile(r"^(?:geoip|geosite)-[0-9a-f]{20}\.dat$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_URL_FIELD = {GEOIP: GEO_IP, GEOSITE: GEO_SITE}
# An address of ours in a profile that came back from an app.
_OWN_URL_RE = re.compile(r"/geo/[A-Za-z0-9_-]{16,64}/(geoip|geosite)\.dat$")
META_OWN = "geo_own"
OWN_NAME_RE = re.compile(rf"^{OWN_PREFIX}[a-z0-9](?:[a-z0-9-]{{0,28}}[a-z0-9])?$")
# How many entries of the own categories, all of them together, a config has in it.
OWN_WRITTEN_MAX = 300
GITHUB = "https://github.com/Loyalsoldier/v2ray-rules-dat/releases"
_GITHUB_URL = {kind: f"{GITHUB}/latest/download/{name}" for kind, name in FILE_NAMES.items()}


@dataclass(frozen=True, slots=True)
class ServedFile:
    name: str
    size: int
    sha256: str
    # Category → records.
    categories: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Serving:
    """*on*: new profiles point here. Switched off, the files stay where they are for the apps that
    still have the address. *changed_at*: when what an app would download last became another."""

    on: bool
    secret: str
    changed_at: int
    original: str
    built_at: int
    files: Mapping[str, ServedFile]

    def lacks(self, data: Mapping[str, Any]) -> tuple[str, ...]:
        """The categories the profile names and the files do not have."""
        return tuple(f"{kind}:{code}" for kind, code in categories_of(data) if code not in self.files[kind].categories)


def categories_of(data: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """(geosite / geoip, category) for every category the profile names, in its order."""
    found: dict[tuple[str, str], None] = {}
    for name in LISTS.values():
        value = data.get(name)
        for entry in value if isinstance(value, list) else ():
            named = category_of(str(entry))
            if named is not None:
                found[named] = None
    return tuple(found)


# ── the file ─────────────────────────────────────────────────────────────────


def write_serving(root: Path, serving: Serving) -> None:
    data = {
        "version": 1, "on": serving.on, "secret": serving.secret, "changed_at": serving.changed_at,
        "original": serving.original, "built_at": serving.built_at,
        "files": {kind: {"name": f.name, "size": f.size, "sha256": f.sha256, "categories": dict(f.categories)}
                  for kind, f in serving.files.items()},
    }
    fd, tmp = tempfile.mkstemp(dir=root, prefix=f".{MANIFEST}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, root / MANIFEST)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise


def _number(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("not a number")
    return value


def _file(raw: object) -> ServedFile:
    if not isinstance(raw, dict) or not _NAME_RE.match(str(raw.get("name"))) or not _DIGEST_RE.match(str(raw.get("sha256"))):
        raise ValueError("not a file")
    listed = raw.get("categories")
    if not isinstance(listed, dict):
        raise ValueError("no categories")
    return ServedFile(str(raw["name"]), _number(raw.get("size")), str(raw["sha256"]), {str(k): _number(v) for k, v in listed.items()})


def read_serving(root: Path) -> Serving | None:
    """What is given now; None: nothing (never built, or the file or one of those it names is not there)."""
    try:
        with (root / MANIFEST).open("rb") as fh:
            raw = fh.read(_MANIFEST_MAX + 1)
        data = json.loads(raw) if len(raw) <= _MANIFEST_MAX else None
        if not isinstance(data, dict) or data.get("version") != 1 or not _SECRET_RE.match(str(data.get("secret"))):
            return None
        files = {kind: _file(data["files"][kind]) for kind in GEO_KINDS}
        if not all((root / SERVED / f.name).is_file() for f in files.values()):
            return None
        return Serving(on=data.get("on") is True, secret=str(data["secret"]), changed_at=_number(data.get("changed_at")),
                       original=str(data.get("original") or ""), built_at=_number(data.get("built_at")), files=files)
    except (OSError, ValueError, KeyError, TypeError):
        return None


# ── a profile with our addresses ─────────────────────────────────────────────


def base_url(host: str, port: int, secret: str) -> str:
    """``https://<host>[:<port>]/geo/<secret>``, the folder the files stand in."""
    return f"https://{host}{'' if port == 443 else f':{port}'}/geo/{secret}"


def dressed(data: Mapping[str, Any], serving: Serving | None, base: str | None) -> Mapping[str, Any]:
    """The profile as an app gets it. Our files have all it names: their addresses, below *base*. If
    not, its own links stay. LastUpdated is not older than the files: an app loads them again only
    when it grows.

    :class:`RoutingError`: it names a category of the admin's own, which only our files have."""
    if serving is None:
        return _without_own(data)
    stamp = str(data.get(LAST_UPDATED) or "")
    before = int(stamp) if stamp.isascii() and stamp.isdigit() and len(stamp) <= 12 else 0
    fresh = changed(data, **{LAST_UPDATED: str(serving.changed_at)}) if serving.changed_at > before else data
    if not serving.on or not base or serving.lacks(data):
        return _without_own(fresh)
    ours = changed(fresh, **{name: f"{base}/{FILE_NAMES[kind]}" for kind, name in _URL_FIELD.items()})
    return ours if len(happ_value(ours)) <= HEADER_MAX else _without_own(fresh)


def _without_own(data: Mapping[str, Any]) -> Mapping[str, Any]:
    own = [f"{kind}:{code}" for kind, code in categories_of(data) if is_own(code)]
    if own:
        raise RoutingError("rt_err_geo_own", key="rt_err_geo_own", params={"names": ", ".join(own[:5])})
    return data


def undressed(data: Mapping[str, Any]) -> dict[str, Any]:
    """A profile that came back from an app: our addresses become GitHub's again. (They name one
    server and its secret; what a profile keeps is where the files are from.)"""
    fields = {}
    for name in _URL_FIELD.values():
        match = _OWN_URL_RE.search(str(data.get(name) or ""))
        if match is not None:
            fields[name] = _GITHUB_URL[match.group(1)]
    return changed(data, **fields)


# ── the admin's own categories ───────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class OwnCategory:
    name: str
    sites: tuple[str, ...] = ()
    ips: tuple[str, ...] = ()

    @property
    def entries(self) -> tuple[str, ...]:
        return (*self.sites, *self.ips)

    @property
    def rules(self) -> tuple[str, ...]:
        """What a profile calls it: ``geosite:my-direct``, ``geoip:my-direct``."""
        return tuple(f"{kind}:{self.name}" for kind, items in ((GEOSITE, self.sites), (GEOIP, self.ips)) if items)

    @property
    def version(self) -> str:
        return digest(self.name, *self.sites, "|", *self.ips)


def read_own(raw: str | None) -> dict[str, OwnCategory]:
    """The stored ones (``schema_meta`` :data:`META_OWN`), by name."""
    try:
        data = json.loads(raw) if raw else {}
        return {name: OwnCategory(name, tuple(map(str, item["sites"])), tuple(map(str, item["ip"])))
                for name, item in sorted(data.items()) if OWN_NAME_RE.match(name)}
    except (ValueError, TypeError, KeyError, AttributeError):
        logger.warning("schema_meta %s cannot be read: no categories of the admin's own", META_OWN)
        return {}


def names_own(data: Mapping[str, Any]) -> bool:
    return any(is_own(code) for _kind, code in categories_of(data))


def own_written(data: Mapping[str, Any], own: Mapping[str, OwnCategory]) -> Mapping[str, Any]:
    """The profile with the entries of the admin's own categories in the place of their names. An app that has
    not got our files yet would not start with a name its files do not have. A category that would make them
    more than :data:`OWN_WRITTEN_MAX` is left out, and so is one that is gone."""
    if not names_own(data):
        return data
    left, fields = OWN_WRITTEN_MAX, {}
    for name in LISTS.values():
        found: list[str] = []
        for entry in map(str, data.get(name) or ()):
            kind, code = category_of(entry) or ("", "")
            if not is_own(code):
                found.append(entry)
                continue
            category = own.get(code, OwnCategory(code))
            entries = category.sites if kind == GEOSITE else category.ips
            if len(entries) > left or entry.partition(":")[2].startswith("!"):
                logger.warning("the own category %s is left out of the configs with rules of their own", code)
                continue
            left -= len(entries)
            found += entries
        fields[name] = found
    return changed(data, **fields)
