"""Key types of the admin's own — a factory key type with settings of the client's side.

docs/key-types.md. Pure logic (no database, no I/O): the bot, the subscription process and the
tests all use it. The admin's side (create, change, delete) is services/key_types_admin.py.

* An own type is a **base** — one of the five factory key types (services/key_templates.MEMBERS)
  — with a name, a name template and **settings**. The base never changes: it is the protocol
  the server's policy asks about, the inbound, the label's prefix, ``{proto}``.
* The settings live in the LINK only (:func:`link_extra`, services/xray.XrayService): nothing on
  the server is changed and nothing of them is written into a key. A key stores the ``code`` of
  its type (``vpn_keys.own_type``), so a changed setting reaches a subscription at its next fetch.
* A setting that is not there means «as usual»: the fingerprint the person chose, the spiderX of
  the pool, ``XRAY_XHTTP_MODE``, and for the rest whatever the client does by itself.
* What a value may be (:func:`check_settings`) follows Xray's own reading of a config
  (infra/conf, transport/internet/splithttp) and the limits of the server's inbound
  (:class:`ServerLimits`): a client asking for more than those is refused by the server.
* A type that is gone or damaged never breaks a subscription: its keys are served with the
  settings of the base (:meth:`KeyTypes.serving`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from services.errors import InvalidOperation
from services.key_templates import MEMBERS, OWN_CODE_MAX, VISIBILITIES, TemplateError, own_code, own_member
from utils.fingerprints import FINGERPRINTS, GONE

logger = logging.getLogger(__name__)

TYPES_MAX = 20
# What the page of the editor calls a type that is not there yet (services/miniapp_state.py): no code.
NEW_CODE = "new"
TYPE_NAME_MAX = 32
# What a stored value may be read as: longer is not one of ours.
SETTINGS_MAX_CHARS = 4096

MODES: tuple[str, ...] = ("auto", "stream-one", "stream-up", "packet-up")
SPIDER_X_MAX = 128
# The largest POST the server takes unless its config says otherwise (Xray's own default).
SERVER_POST_BYTES = 1_000_000

# A setting's value: a word, a flag, a number, or a range «a-b» of two numbers.
Value = str | int | bool
Settings = Mapping[str, Value]


@dataclass(frozen=True, slots=True)
class Setting:
    """One setting. *kind*: ``word`` (one of *words*), ``path``, ``flag``, ``range`` (a number or
    «a-b» between *low* and *high*) or ``number`` (a number only: Xray reads no range there)."""

    name: str
    kind: str
    words: tuple[str, ...] = ()
    low: int = 0
    high: int = 0


FINGERPRINT, SPIDER_X, MODE = "fingerprint", "spiderX", "mode"
PADDING, NO_GRPC, POST_BYTES, POST_INTERVAL = "xPaddingBytes", "noGRPCHeader", "scMaxEachPostBytes", "scMinPostsIntervalMs"
XMUX = "xmux."
CONNECTIONS, CONCURRENCY = XMUX + "maxConnections", XMUX + "maxConcurrency"
KEEP_ALIVE = XMUX + "hKeepAlivePeriod"

# Everything there is, in the order it is shown, written and put into a link.
SETTINGS: dict[str, Setting] = {s.name: s for s in (
    Setting(FINGERPRINT, "word", words=FINGERPRINTS),
    Setting(SPIDER_X, "path"),
    Setting(MODE, "word", words=MODES),
    # Within the server's own range (:class:`ServerLimits`), these are the widest possible.
    Setting(PADDING, "range", low=1, high=65_535),
    Setting(NO_GRPC, "flag"),
    Setting(POST_BYTES, "range", low=10_000, high=100_000_000),
    Setting(POST_INTERVAL, "range", low=1, high=1000),
    Setting(CONNECTIONS, "range", low=1, high=16),
    Setting(CONCURRENCY, "range", low=1, high=128),
    Setting(XMUX + "cMaxReuseTimes", "range", low=1, high=10_000),
    Setting(XMUX + "hMaxRequestTimes", "range", low=1, high=100_000),
    Setting(XMUX + "hMaxReusableSecs", "range", low=10, high=86_400),
    Setting(KEEP_ALIVE, "number", low=0, high=3600),
)}
_TCP_SETTINGS = (FINGERPRINT, SPIDER_X)
_RANGE_RE = re.compile(r"^(\d{1,9})(?:\s*[-–]\s*(\d{1,9}))?$", re.ASCII)


def settings_of(base: str) -> tuple[str, ...]:
    """The names of the settings a type on *base* has: none for Hysteria2, its link has no such."""
    if base == "xray_tcp":
        return _TCP_SETTINGS
    return tuple(SETTINGS) if base.startswith("xray_http_") else ()


# ── a type ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class OwnType:
    """*name_template*: the name of its keys in a client, None — by the style. *damaged*: its
    stored settings cannot be read, so it has none and serves as its base."""

    code: str
    name: str
    base: str
    settings: Settings = field(default_factory=dict)
    name_template: str | None = None
    visibility: str = "admins"
    damaged: bool = False

    @property
    def member(self) -> str:
        """What a template and a slot of a subscription call it: ``own:<code>``."""
        return own_member(self.code)

    def text(self, name: str) -> str | None:
        """A setting as the link writes it, None when it is «as usual»."""
        value = self.settings.get(name)
        return str(value) if value is not None else None


@dataclass(frozen=True, slots=True)
class KeyTypes:
    """The admin's own types as they stand at one moment, the oldest first."""

    items: tuple[OwnType, ...] = ()

    def get(self, code: str | None) -> OwnType | None:
        return next((item for item in self.items if item.code == code), None) if code else None

    def of(self, member: str) -> OwnType | None:
        """The type a template's member names; None: a factory one, or a type that is gone."""
        return self.get(own_code(member))

    def base(self, member: str) -> str | None:
        """The factory key type under *member*; None: a type that is gone."""
        if member in MEMBERS:
            return member
        own = self.of(member)
        return own.base if own is not None else None

    def serving(self, code: str | None, base: str) -> OwnType | None:
        """The type whose settings a key's link is built with. None — no type, or one that is
        gone, damaged or of another base: the key is served as its *base*, with a WARNING."""
        if not code:
            return None
        own = self.get(code)
        if own is not None and not own.damaged and own.base == base:
            return own
        logger.warning("own key type %r is %s: its key is served with the settings of %s", code,
                       "gone" if own is None else "damaged" if own.damaged else f"of {own.base}", base)
        return None


NO_TYPES = KeyTypes()


class KeyTypeCatalog:
    """The bot process's current :class:`KeyTypes`: services/key_types_admin.KeyTypeService, the only
    writer of the table, replaces it after every write; the link builders read it."""

    def __init__(self, snapshot: KeyTypes = NO_TYPES) -> None:
        self._snapshot = snapshot

    @property
    def snapshot(self) -> KeyTypes:
        return self._snapshot

    def replace(self, snapshot: KeyTypes) -> None:
        self._snapshot = snapshot


class OwnTypeGone(InvalidOperation):
    """The type of a key that is being issued is not there (any more), or not for this person."""

    def __init__(self, code: str) -> None:
        super().__init__(f"own key type {code!r} is not there", key="kt_err_gone")


def require_type_for_issue(
    types: KeyTypes, code: str | None, base: str, *, admin: bool, in_bundle: bool = False
) -> OwnType | None:
    """The type a NEW key on *base* is about to be issued with; None: a factory key. A
    subscription's key is asked for by its template, a single one by a person, who must be one
    the type is for. Asked by the services under the lock the key is written under; the insert
    itself asks the table again (repositories/vpn_keys.VpnKeyRepository.create_pending)."""
    if code is None:
        return None
    own = types.get(code)
    if own is None or own.base != base or not (in_bundle or admin or own.visibility == "approved"):
        raise OwnTypeGone(code)
    return own


def offered_types(types: KeyTypes, *, admin: bool) -> tuple[OwnType, ...]:
    """The types a person may issue a single key of; asked again when they do
    (:func:`require_type_for_issue`)."""
    return tuple(own for own in types.items if admin or own.visibility == "approved")


# ── values ───────────────────────────────────────────────────────────────────


def _wrong(name: str) -> TemplateError:
    """What :data:`SETTINGS` lets *name* be."""
    setting = SETTINGS[name]
    params: dict[str, object] = {"field": name}
    if setting.kind == "word":
        params["known"] = ", ".join(setting.words)
    elif setting.kind == "path":
        params["max"] = SPIDER_X_MAX
    elif setting.kind in ("range", "number"):
        params |= {"low": setting.low, "high": setting.high}
    return TemplateError(f"{name}: not a value", key=f"kt_err_{setting.kind}", params=params)


def bounds(value: Value) -> tuple[int, int]:
    """The two ends of a ``range`` value that :func:`canonical` has let through."""
    first, _, last = str(value).partition("-")
    return int(first), int(last or first)


def canonical(name: str, value: object) -> Value | None:
    """*value* of the setting *name* as it is stored — a number, «a-b», a word, a path, True —
    from a config's JSON, the database or what a person wrote. None: «as usual», which is also what a
    flag that is off means. TemplateError: it cannot be this setting's value."""
    setting = SETTINGS[name]
    if value is None or value == "":
        return None
    if setting.kind == "flag":
        if isinstance(value, bool):
            return value or None
        raise _wrong(name)
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise _wrong(name)
    text = str(value).strip()
    if setting.kind == "word":
        word = text.casefold()
        if word not in setting.words:
            raise _wrong(name)
        return word
    if setting.kind == "path":
        if not text.startswith("/") or len(text) > SPIDER_X_MAX or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
            raise _wrong(name)
        return text
    found = _RANGE_RE.match(text)
    if found is None or (found[2] is not None and setting.kind == "number"):
        raise _wrong(name)
    low, high = int(found[1]), int(found[2] or found[1])
    if low > high or low < setting.low or high > setting.high:
        raise _wrong(name)
    return low if low == high else f"{low}-{high}"


def parse_settings(raw: str) -> dict[str, Value]:
    """The settings of a type from its stored JSON; ValueError when it is not one of ours. A
    fingerprint that is gone (utils/fingerprints.py) was one of ours: the type has none now, and
    keeps the rest."""
    data = json.loads(raw) if len(raw) <= SETTINGS_MAX_CHARS else None
    if not isinstance(data, dict) or not set(data) <= set(SETTINGS):
        raise ValueError("not the settings of a key type")
    if data.get(FINGERPRINT) in GONE:
        del data[FINGERPRINT]
    try:
        values = {name: canonical(name, data[name]) for name in SETTINGS if name in data}
    except TemplateError as exc:
        raise ValueError(str(exc)) from None
    return {name: value for name, value in values.items() if value is not None}


def type_version(own: OwnType) -> str:
    """A digest of everything a save can change: two equal states are one version."""
    said = json.dumps([own.name, own.name_template or "", own.visibility, dump_settings(own.settings), own.damaged],
                      ensure_ascii=False)
    return hashlib.sha256(said.encode()).hexdigest()[:8]


def dump_settings(settings: Settings) -> str:
    return json.dumps({name: settings[name] for name in SETTINGS if name in settings}, separators=(",", ":"), ensure_ascii=False)


# ── what the server takes ────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ServerLimits:
    """What the XHTTP inbound accepts. The defaults are Xray's own, used when the config could
    not be read (*known* is False then)."""

    mode: str = "auto"
    post_bytes: int = SERVER_POST_BYTES
    padding: tuple[int, int] = (100, 1000)
    known: bool = False

    @property
    def modes(self) -> tuple[str, ...]:
        """The client modes it takes (transport/internet/splithttp/hub.go). ``auto`` of a client
        is ``stream-one`` through REALITY, which every mode but ``packet-up`` takes."""
        taken = {"auto": MODES, "": MODES, "packet-up": ("packet-up",), "stream-up": ("auto", "stream-one", "stream-up"),
                 "stream-one": ("auto", "stream-one")}
        return taken.get(self.mode, MODES)


def limits_of(config: Mapping[str, object], inbound_tag: str) -> ServerLimits | None:
    """The limits of the inbound *inbound_tag* of an Xray config; None: it is not there."""
    inbounds = config.get("inbounds")
    for inbound in inbounds if isinstance(inbounds, list) else ():
        if not isinstance(inbound, dict) or inbound.get("tag") != inbound_tag:
            continue
        stream = inbound.get("streamSettings")
        stream = stream if isinstance(stream, dict) else {}
        said = stream.get("xhttpSettings") or stream.get("splithttpSettings")
        said = said if isinstance(said, dict) else {}
        # «extra» replaces everything next to it but the host, the path and the mode.
        extra = said.get("extra")
        values = extra if isinstance(extra, dict) else said
        usual = ServerLimits()
        post, padding = _server_range(values.get(POST_BYTES)), _server_range(values.get(PADDING))
        mode = str(said.get("mode") or "auto")
        return ServerLimits(mode=mode if mode in MODES else "auto", post_bytes=post[1] if post else usual.post_bytes,
                            padding=padding or usual.padding, known=True)
    return None


def _server_range(value: object) -> tuple[int, int] | None:
    """A range of the server's config; None: not set (0 is «not set» to Xray)."""
    found = _RANGE_RE.match(str(value).strip()) if isinstance(value, str | int) and not isinstance(value, bool) else None
    if found is None:
        return None
    low, high = sorted((int(found[1]), int(found[2] or found[1])))
    return (low, high) if high else None


# ── checks ───────────────────────────────────────────────────────────────────


def check_settings(base: str, settings: Settings, limits: ServerLimits) -> list[tuple[str, TemplateError]]:
    """(the setting, why it cannot be saved) for everything wrong with *settings*."""
    found: list[tuple[str, TemplateError]] = []

    def wrong(name: str, key: str, **params: object) -> None:
        found.append((name, TemplateError(f"{name}: {key}", key=key, params={"field": name, **params})))

    values: dict[str, Value] = {}
    for name, value in settings.items():
        if name not in settings_of(base):
            wrong(name, "kt_err_field")
            continue
        try:
            read = canonical(name, value)
        except TemplateError as exc:
            found.append((name, exc))
            continue
        if read is not None:
            values[name] = read
    if MODE in values and values[MODE] not in limits.modes:
        wrong(MODE, "kt_err_mode_server", mode=limits.mode, known=", ".join(limits.modes))
    if POST_BYTES in values and bounds(values[POST_BYTES])[1] > limits.post_bytes:
        wrong(POST_BYTES, "kt_err_post_server", high=limits.post_bytes)
    if PADDING in values:
        (low, high), (least, most) = bounds(values[PADDING]), limits.padding
        if low < least or high > most:
            wrong(PADDING, "kt_err_padding_server", low=least, high=most)
    if CONNECTIONS in values and CONCURRENCY in values:
        wrong(CONCURRENCY, "kt_err_xmux_both", other=CONNECTIONS)
    return found


def warnings_of(base: str, settings: Settings, usual_mode: str) -> list[str]:
    """The i18n keys of what is worth knowing about *settings* that can be saved. *usual_mode*:
    ``XRAY_XHTTP_MODE``, the mode of a type that names none."""
    if base not in MEMBERS or not base.startswith("xray_http_"):
        return []
    out = []
    if (POST_BYTES in settings or POST_INTERVAL in settings) and settings.get(MODE, usual_mode) != "packet-up":
        out.append("kt_warn_packet_up")
    if any(name.startswith(XMUX) for name in settings):
        out.append("kt_warn_xmux")
    return out


# ── the link ─────────────────────────────────────────────────────────────────


def link_extra(settings: Settings) -> dict[str, object] | None:
    """The ``extra`` of an XHTTP link; None: nothing to say, no ``extra`` at all."""
    extra: dict[str, object] = {name: settings[name] for name in (PADDING, NO_GRPC, POST_BYTES, POST_INTERVAL)
                                if name in settings}
    xmux = {name.removeprefix(XMUX): settings[name] for name in SETTINGS if name.startswith(XMUX) and name in settings}
    if xmux:
        extra["xmux"] = xmux
    return extra or None


# ── codes ────────────────────────────────────────────────────────────────────

_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i", "й": "y",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
})


def code_for(name: str, taken: Iterable[str]) -> str:
    """A code for a new type called *name*: its letters in Latin, with a number behind when it
    is *taken* — by a type that was deleted as well, for its old keys still name it."""
    plain = re.sub(r"[^a-z0-9]+", "-", name.casefold().translate(_TRANSLIT)).strip("-")
    base = plain[:OWN_CODE_MAX].strip("-") or "type"
    used, code, number = {NEW_CODE, *taken}, base, 2
    while code in used:
        tail = f"-{number}"
        code, number = base[: OWN_CODE_MAX - len(tail)].rstrip("-") + tail, number + 1
    return code


def known_visibility(value: str) -> str:
    """Who may issue a single key of the type; anything else reads as the admins only."""
    return value if value in VISIBILITIES else "admins"
