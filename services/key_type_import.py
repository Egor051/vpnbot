"""«📥 Из ссылки или JSON»: the client settings of somebody's link, for a key type of the admin's own.

docs/key-types.md. Pure logic: a ``vless://`` link, or the JSON of an Xray config — ``extra``,
``xhttpSettings``, ``streamSettings`` or a whole outbound — goes in, :class:`Imported` comes out.

* A link holds somebody's access: its address and UUID. Nothing of what is not a setting of ours
  leaves this module, not even in an error: :class:`Imported` names the fields it left out, never
  their values, and what cannot be read is told by a key without the text (``from None``: a JSON
  error carries the whole document in it).
* The input is bounded before it is parsed: :data:`IMPORT_MAX_BYTES`, :data:`DEPTH_MAX`.
* A value that a type cannot have, or that the server would refuse, is not taken; it is told with
  the reason, and the rest can still be saved.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

from services.document_text import DocumentError
from services.key_templates import TemplateError
from services.key_types import (
    FINGERPRINT,
    MODE,
    NO_GRPC,
    PADDING,
    POST_BYTES,
    POST_INTERVAL,
    SETTINGS,
    SPIDER_X,
    XMUX,
    ServerLimits,
    Value,
    canonical,
    check_settings,
    settings_of,
)

IMPORT_MAX_BYTES = 16 * 1024
DEPTH_MAX = 12
_PARAMS_MAX = 64
# A field of somebody's JSON as it is shown: a word, not a text.
_NAME_MAX = 40

_TCP = ("tcp", "raw")
_XHTTP = ("xhttp", "splithttp")
_XHTTP_KEYS = ("xhttpSettings", "splithttpSettings")
_TCP_KEYS = ("tcpSettings", "rawSettings")
_REALITY = "realitySettings"
_STREAM_KEYS = {"network", "security", _REALITY, "tlsSettings", *_XHTTP_KEYS, *_TCP_KEYS}
_EXTRA_FIELDS = (PADDING, NO_GRPC, POST_BYTES, POST_INTERVAL)
_XMUX = "xmux"
# What an ``xhttpSettings`` says beside its ``extra``.
_XHTTP_OWN = ("host", "path", MODE)
# Fields our own server says to a client; everything else unknown would need a server set up for it.
_SERVER_FIELDS = {
    "address", "port", "id", "uuid", "flow", "encryption", "network", "type", "security", "servername", "sni", "publickey",
    "password", "pbk", "shortid", "sid", "path", "host", "alpn", "show", "headertype", "name", "tag", "protocol", "pqv",
    "mldsa65verify",
}


@dataclass(frozen=True, slots=True)
class Refused:
    """A setting that was there and was not taken, with the reason."""

    name: str
    error: TemplateError


@dataclass(frozen=True, slots=True)
class Imported:
    """*settings*: what was taken. *states*: every setting the source has a say about — one of them
    that is not in *settings* is «as usual» there. *skipped*: the fields our server decides;
    *unsupported*: those that need a server set up for them. Names only."""

    base: str
    settings: Mapping[str, Value]
    states: frozenset[str]
    skipped: tuple[str, ...] = ()
    unsupported: tuple[str, ...] = ()
    refused: tuple[Refused, ...] = ()


@dataclass(slots=True)
class _Found:
    base: str = ""
    values: dict[str, object] = field(default_factory=dict)
    states: set[str] = field(default_factory=set)
    skipped: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)

    def left(self, names: Iterable[str]) -> None:
        for name in names:
            into = self.skipped if name.casefold() in _SERVER_FIELDS else self.unsupported
            if len(into) < _PARAMS_MAX and (shown := _shown(name)) not in into:
                into.append(shown)


def _shown(name: str) -> str:
    plain = "".join(ch for ch in name if ch.isprintable())
    return plain if len(plain) <= _NAME_MAX else plain[: _NAME_MAX - 1] + "…"


def _unreadable(key: str = "kt_imp_err_unreadable", **params: object) -> DocumentError:
    return DocumentError("the import cannot be read", key=key, params=params)


# ── JSON ─────────────────────────────────────────────────────────────────────


def _depth(text: str) -> int:
    """How deep the brackets of *text* go, those in strings aside."""
    deepest = depth = 0
    quoted = escaped = False
    for ch in text:
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif ch in "]}":
            depth -= 1
    return deepest


def _json(text: str) -> dict[str, object]:
    if _depth(text) > DEPTH_MAX:
        raise _unreadable("kt_imp_err_deep")
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise _unreadable() from None
    if not isinstance(data, dict):
        raise _unreadable()
    return data


def _dict(value: object) -> dict[str, object]:
    """An object of the config; an empty one for anything else."""
    return value if isinstance(value, dict) else {}


# ── what a config says ───────────────────────────────────────────────────────


def _read_extra(found: _Found, extra: Mapping[str, object]) -> None:
    """The fields of ``extra``. All of them are stated by it: one that is not there is the client's own."""
    found.base = "xray_http_base"
    found.states |= {name for name in SETTINGS if name in _EXTRA_FIELDS or name.startswith(XMUX)}
    for name, value in extra.items():
        if name in _EXTRA_FIELDS:
            found.values[name] = value
        elif name == _XMUX and isinstance(value, dict):
            for inner, amount in value.items():
                if XMUX + inner in SETTINGS:
                    found.values[XMUX + inner] = _amount(XMUX + inner, amount)
                else:
                    found.left([XMUX + inner])
        else:
            found.left([name])


def _amount(name: str, value: object) -> object:
    """0 of xmux is «no limit», which is what a field that is not there means next to the others."""
    return None if SETTINGS[name].low > 0 and not isinstance(value, bool) and str(value).strip() in ("0", "0-0") else value


def _read_xhttp(found: _Found, said: Mapping[str, object]) -> None:
    """``xhttpSettings``: Xray reads ``extra``, when there is one, INSTEAD of everything next to it but
    the host, the path and the mode."""
    said = dict(said)
    extra = said.pop("extra", None)
    mode = said.pop(MODE, None)
    if isinstance(extra, dict):
        found.left(name for name in said if name not in _EXTRA_FIELDS and name != _XMUX)
        _read_extra(found, extra)
    else:
        found.left(name for name in said if name in _XHTTP_OWN)
        _read_extra(found, {name: value for name, value in said.items() if name not in _XHTTP_OWN})
    found.states.add(MODE)
    found.values[MODE] = mode


def _read_stream(found: _Found, stream: Mapping[str, object]) -> None:
    network = str(stream.get("network") or "tcp").casefold()
    if network in _XHTTP:
        _read_xhttp(found, next((_dict(stream[key]) for key in _XHTTP_KEYS if key in stream), {}))
    elif network in _TCP:
        found.base = "xray_tcp"
    else:
        raise _unreadable("kt_imp_err_transport")
    found.states |= {FINGERPRINT, SPIDER_X}
    for name, value in stream.items():
        if name in (_REALITY, "tlsSettings"):
            inside = _dict(value)
            for setting in (FINGERPRINT, SPIDER_X):
                if setting in inside:
                    found.values[setting] = inside[setting]
            found.left(key for key in inside if key not in (FINGERPRINT, SPIDER_X))
        elif name not in _XHTTP_KEYS:
            # ``tcpSettings`` of a plain TCP says nothing; a header in it is one our server does not speak.
            found.left(_dict(value) if name in _TCP_KEYS else [name])


def _read_config(found: _Found, data: Mapping[str, object]) -> None:
    """Whichever part of a config *data* is."""
    if isinstance(data.get("streamSettings"), dict):
        found.left(name for name in data if name not in ("streamSettings", "settings"))
        if "settings" in data:
            found.left(("address", "port", "id", "flow", "encryption"))
        _read_stream(found, _dict(data["streamSettings"]))
    elif any(name in data for name in ("extra", *_XHTTP_OWN)):
        _read_xhttp(found, data)
        if not any(name in data for name in _XHTTP_OWN):  # ``extra`` alone has no say about the mode
            found.states.discard(MODE)
    elif _STREAM_KEYS & set(data):
        if "network" not in data and any(name in data for name in _XHTTP_KEYS):
            data = {**data, "network": "xhttp"}
        _read_stream(found, data)
    elif _XMUX in data or any(name in data for name in _EXTRA_FIELDS):
        _read_extra(found, data)
    else:
        raise _unreadable("kt_imp_err_unknown")


# ── a link ───────────────────────────────────────────────────────────────────


def _read_link(found: _Found, text: str) -> None:
    try:
        parts = urlsplit(text)
        params = dict(parse_qsl(parts.query, max_num_fields=_PARAMS_MAX))
    except ValueError:
        raise _unreadable() from None
    if "@" not in parts.netloc:
        raise _unreadable()
    network = params.get("type", "tcp").casefold()
    if network in _XHTTP:
        extra = params.get("extra", "")
        _read_extra(found, _json(extra) if extra.strip() else {})
        found.states.add(MODE)
        found.values[MODE] = params.get(MODE)
    elif network in _TCP:
        found.base = "xray_tcp"
    else:
        raise _unreadable("kt_imp_err_transport")
    found.states |= {FINGERPRINT, SPIDER_X}
    found.values |= {FINGERPRINT: params.get("fp"), SPIDER_X: params.get("spx")}
    ours = {"fp", "spx", *((MODE, "extra") if network in _XHTTP else ())}
    found.left(["address", "port", "uuid", *(name for name in params if name not in ours)])


# ── the whole ────────────────────────────────────────────────────────────────


def read_import(text: str, limits: ServerLimits) -> Imported:
    """What *text* says about the client's side. :class:`DocumentError`: nothing can be read from it."""
    text = text.strip().removeprefix("\ufeff").strip()
    if len(text.encode("utf-8", "replace")) > IMPORT_MAX_BYTES:
        raise _unreadable("kt_imp_err_size", max=IMPORT_MAX_BYTES // 1024)
    found = _Found()
    if text[:8].casefold() == "vless://":
        # The name after «#» may have spaces in it; another line is another link.
        if len(text.splitlines()) > 1 or any(ch.isspace() for ch in text.partition("#")[0]):
            raise _unreadable("kt_imp_err_one")
        _read_link(found, text)
    elif text.startswith("{"):
        _read_config(found, _json(text))
    else:
        raise _unreadable("kt_imp_err_unknown")
    return _checked(found, limits)


def _checked(found: _Found, limits: ServerLimits) -> Imported:
    """The values a type can have, by the checks its save makes; the others with the reason."""
    known = settings_of(found.base)
    settings: dict[str, Value] = {}
    refused: list[Refused] = []
    for name in known:
        try:
            value = canonical(name, found.values.get(name))
        except TemplateError as exc:
            refused.append(Refused(name, exc))
            continue
        if value is not None:
            settings[name] = value
    for name, error in check_settings(found.base, settings, limits):
        # Of the two that cannot be together the number of connections stays: it is what is wrong last.
        if settings.pop(name, None) is not None:
            refused.append(Refused(name, error))
    return Imported(base=found.base, settings=settings, states=frozenset(name for name in found.states if name in known),
                    skipped=tuple(found.skipped), unsupported=tuple(found.unsupported), refused=tuple(refused))
