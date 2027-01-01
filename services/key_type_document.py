"""A key type of the admin's own as TEXT (docs/key-types.md): «📝 Редактировать текстом» and the form
of the mini app. The one reader and the one writer; pure logic, no database. Whether a type can be
saved is services/key_types_admin.py's to say, with the checks a button goes through.

::

    тип: VLESS Safari
    версия: 3f9a1c0e
    основа: vless-tcp
    доступ: админам
    имя в клиенте: {flag} {type}

    fingerprint: safari
    spiderX:

* The words are Russian or English, whatever the reader's language; a setting is written by its
  technical name.
* A setting left empty is «as usual». A line that is not there leaves its field as it is — in a new
  type, as the base has it.
* A line that starts with ``#`` is a comment.
* ``версия`` is services/key_types.type_version: a text made from another state is noticed.
* The base of a type that exists never changes: another one is an error, not a change.

The reader goes to the end and returns all its problems with their line numbers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from services.document_text import Problem, Reader, comments, head, lines_of, norm, reading, shown, word
from services.key_templates import MEMBERS, TemplateError
from services.key_types import (
    CONCURRENCY,
    CONNECTIONS,
    FINGERPRINT,
    MODE,
    MODES,
    NO_GRPC,
    SETTINGS,
    XMUX,
    OwnType,
    Settings,
    Value,
    canonical,
    settings_of,
    type_version,
)
from services.template_document import MEMBER_OF, Change, member_word, visibility_word, visibility_words
from utils.fingerprints import FINGERPRINTS

_FIELDS = ("name", "version", "base", "visibility", "name_template")
_FLAG_WORDS = {"yes": "yes", "no": "no"}


@dataclass(frozen=True, slots=True)
class TypeDoc:
    """A type as it was written; None: the field is not in the document. *settings*: those that are,
    None — written empty, «as usual»."""

    name: str | None = None
    version: str | None = None
    base: str | None = None
    visibility: str | None = None
    name_template: str | None = None
    settings: Mapping[str, Value | None] = field(default_factory=dict)
    lines: Mapping[str, int] = field(default_factory=dict)


def _field_word(name: str) -> str:
    return word(f"kt_doc_field_{name}")


def flag_word(value: object) -> str:
    """How a flag is written: «да» / «нет»."""
    return word(f"kt_doc_flag_{'yes' if value else 'no'}")


def value_word(value: Value | None) -> str:
    """A setting as the document writes it, '' when it is «as usual»."""
    if value is None:
        return ""
    return flag_word(value) if isinstance(value, bool) else str(value)


# ── writing ──────────────────────────────────────────────────────────────────


def write_type(own: OwnType, *, version: bool = True) -> str:
    """The whole type: its fields, then every setting its base has, the ones «as usual» empty.
    *version* False: a sample of a type that is not there yet."""
    names = settings_of(own.base)
    help_lines = comments("kt_doc_help") if version else comments(
        "kt_doc_help_new", known=", ".join(member_word(member) for member in MEMBERS))
    if names:
        help_lines += comments("kt_doc_help_settings", fingerprint=FINGERPRINT, fingerprints=", ".join(FINGERPRINTS))
    if len(names) > 2:
        help_lines += comments("kt_doc_help_xhttp", mode=MODE, modes=", ".join(MODES), flag=NO_GRPC, yes=flag_word(True),
                               connections=CONNECTIONS, concurrency=CONCURRENCY)
    lines = [
        *help_lines,
        f"{_field_word('name')}: {own.name}".rstrip(),
        *([f"{_field_word('version')}: {type_version(own)}"] if version else []),
        f"{_field_word('base')}: {member_word(own.base)}",
        f"{_field_word('visibility')}: {visibility_word(own.visibility)}",
        f"{_field_word('name_template')}: {own.name_template or ''}".rstrip(),
        *([""] if names else []),
        *(f"{name}: {value_word(own.settings.get(name))}".rstrip() for name in names),
    ]
    return "\n".join(lines) + "\n"


# ── reading ──────────────────────────────────────────────────────────────────

# A setting by its technical name, in any case; one of xmux without its prefix as well.
_SETTING_OF = {norm(name.removeprefix(XMUX)): name for name in SETTINGS} | {norm(name): name for name in SETTINGS}


def _setting(read: Reader, line: int, name: str, written: str, flags: Mapping[str, str]) -> Value | None:
    value: object = written
    if SETTINGS[name].kind == "flag" and written:
        # Anything but a yes or a no stays a word, which canonical() refuses.
        value = {"yes": True, "no": False}.get(flags.get(norm(written), ""), written)
    try:
        return canonical(name, value)
    except TemplateError as exc:
        read.failed(line, exc)
        return None


def parse_type(text: str) -> tuple[TypeDoc, list[Problem]]:
    """The document and everything that is wrong with how it is written."""
    fields = reading("kt_doc_field_", {name: name for name in _FIELDS})
    who = visibility_words()
    flags = reading("kt_doc_flag_", _FLAG_WORDS)
    read = Reader()
    values: dict[str, str | None] = {}
    settings: dict[str, Value | None] = {}
    lines: dict[str, int] = {}
    for no, raw in enumerate(lines_of(text), start=1):
        body = raw.strip()
        if not body or body.startswith("#"):
            continue
        said = head(body)
        name = (fields.get(said[0]) or _SETTING_OF.get(said[0])) if said is not None else None
        if said is None or name is None:
            read.wrong(no, "tpl_doc_err_field", value=shown(body.partition(":")[0].strip()),
                       known=", ".join([*(_field_word(f) for f in _FIELDS), *SETTINGS]))
            continue
        if name in lines:
            read.wrong(no, "tpl_doc_err_twice", field=shown(body.partition(":")[0].strip()), first=lines[name])
            continue
        lines[name] = no
        if name in SETTINGS:
            settings[name] = _setting(read, no, name, said[1], flags)
        elif name == "base":
            values[name] = read.choice(no, _field_word("base"), said[1], MEMBER_OF, [member_word(m) for m in MEMBERS])
        elif name == "visibility":
            values[name] = read.choice(no, _field_word("visibility"), said[1], who,
                                       [visibility_word(v) for v in ("approved", "admins")])
        else:
            values[name] = said[1]
    if "name" not in lines:
        read.wrong(None, "tpl_doc_err_whole", field=_field_word("name"))
    return TypeDoc(
        name=values.get("name"), version=values.get("version"), base=values.get("base"), visibility=values.get("visibility"),
        name_template=values.get("name_template"), settings=settings, lines=lines,
    ), read.problems


def apply_type(doc: TypeDoc, old: OwnType) -> OwnType:
    """*old* with what *doc* says; what it does not say stays."""
    settings = {name: value for name, value in {**old.settings, **doc.settings}.items() if value is not None}
    name_template = old.name_template
    if doc.name_template is not None and doc.name_template != (old.name_template or "").strip():
        name_template = doc.name_template or None
    return replace(old, name=old.name if doc.name is None else doc.name, name_template=name_template,
                   visibility=doc.visibility or old.visibility, settings=settings)


# ── was → now ────────────────────────────────────────────────────────────────


def setting_changes(old: Settings, new: Settings) -> list[Change]:
    return [Change("field", name, value_word(old.get(name)), value_word(new.get(name)))
            for name in SETTINGS if old.get(name) != new.get(name)]


def type_changes(old: OwnType, new: OwnType) -> list[Change]:
    """What saving *new* over *old* changes, in the order of the document. A setting's name is its
    technical one, the other fields are ``name``, ``visibility`` and ``name_template``."""
    out: list[Change] = []
    if old.name != new.name:
        out.append(Change("field", "name", old.name, new.name))
    if old.visibility != new.visibility:
        out.append(Change("field", "visibility", visibility_word(old.visibility), visibility_word(new.visibility)))
    if (old.name_template or "") != (new.name_template or ""):
        out.append(Change("field", "name_template", old.name_template or "", new.name_template or ""))
    return [*out, *setting_changes(old.settings, new.settings)]
