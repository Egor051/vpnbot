"""Subscription templates, placeholders and single keys as TEXT (docs/key-templates.md).

The one reader and the one writer of the format: the message and the ``.txt`` file of «📝
Редактировать текстом» and the mini app all come through here. Pure logic, no database;
whether a document can be saved is services/key_templates_admin.py's to say, with the checks
every other way of editing goes through.

A template::

    шаблон: Семья
    версия: 3f9a1c0e
    стиль: базовая
    доступ: всем
    описание: Для домашних устройств
      вторая строка
    описание англ:

    vless      | напрямую       | {flag} Основной {rand}
    hysteria2  | relay:ru1      |

* The words are Russian or English, whatever the reader's language (``tpl_doc_*`` of the
  catalogues: the first word is written, those after ``|`` are read as well).
* The order of the lines is the order of the keys in the client. The third column is the name
  template: everything after the second ``|``, so a ``|`` in a name needs no escape. Empty:
  the name by the style.
* A line that starts with ``#`` is a comment. A further line of a description starts with a
  space (two are written), so nothing in it — ``#``, ``|``, ``стиль: …`` — is read as anything
  else. A line without the space right under a description is its line too, unless it says
  something of its own.
* The name (the version, for the settings) must be there: without it this is a part of a
  document. Any other field that is not there stays as it is; an empty description is the
  automatic one.
* ``версия`` is a digest of what the document holds (:func:`template_version`): a document made
  from another state of the template is noticed, and two equal states are the same version.

Every reader goes to the end and returns all its problems with their line numbers.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from i18n import t, use_locale
from services.key_templates import (
    MEMBERS,
    PLACEHOLDERS_MAX,
    ROUTE_DIRECT,
    ROUTE_EXTERNAL,
    ROUTE_INTERNAL,
    ROUTE_RELAY_PREFIX,
    ROUTE_RELAYS,
    BundleTemplate,
    Placeholder,
    TemplateError,
    TemplateMember,
    dump_members,
    dump_placeholders,
    route_ok,
)
from services.template_text import LANGUAGES, normalize_description, template_title, titles_of

# A file larger than any template there can be (40 members, two descriptions) is not read.
FILE_MAX_BYTES = 128 * 1024
# After so many problems the rest of a document says nothing new.
PROBLEMS_MAX = 100
_SHOWN = 40

# How a member is written, then what else is read.
MEMBER_WORDS: dict[str, tuple[str, ...]] = {
    "xray_tcp": ("vless", "vless-tcp", "xray-tcp", "tcp"),
    "xray_http_base": ("xhttp-base", "xray-http-base"),
    "xray_http_multi": ("xhttp-multi", "xray-http-multi"),
    "xray_http_antisib": ("xhttp-antisib", "xray-http-antisib"),
    "hysteria2": ("hysteria2", "hysteria-2", "hy2"),
}
_MEMBER_OF = {word: member for member, words in MEMBER_WORDS.items() for word in words}
_ROUTE_WORDS = {ROUTE_DIRECT: "direct", ROUTE_RELAYS: "relays", ROUTE_INTERNAL: "internal", ROUTE_EXTERNAL: "external"}
_FIELDS = ("name", "version", "kind", "visibility", "description", "description_en")
_KIND_WORDS = {"basic": "basic", "extended": "extended"}
_VISIBILITY_WORDS = {"approved": "everybody", "admins": "admins"}
_RELAY_RE = re.compile(r"^relay\s*:\s*(\S+)$")
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—−", "-"))
_PLACEHOLDER_LINE_RE = re.compile(r"^([^\s=@]{1,64})\s*(?:@\s*([^\s=]{1,64})\s*)?=\s*(.*)$")


@dataclass(frozen=True, slots=True)
class Problem:
    """What is wrong, and on which line (None: with the document as a whole)."""

    error: TemplateError
    line: int | None = None


@dataclass(frozen=True, slots=True)
class TemplateDoc:
    """A template as it was written; None: the field is not in the document."""

    name: str | None = None
    version: str | None = None
    kind: str | None = None
    visibility: str | None = None
    description: str | None = None
    description_en: str | None = None
    members: tuple[TemplateMember, ...] = ()
    # Where each field stands, and each member.
    lines: Mapping[str, int] = field(default_factory=dict)
    member_lines: tuple[int, ...] = ()

    def line_of(self, place: str | int | None) -> int | None:
        """The line of a field, or of the member number *place*."""
        if isinstance(place, int):
            return self.member_lines[place] if place < len(self.member_lines) else None
        return self.lines.get(place) if place is not None else None


@dataclass(frozen=True, slots=True)
class SettingsDoc:
    """The placeholders or the single keys as they were written (*items* — by :func:`parse_placeholders_doc`
    / :func:`parse_singles_doc`), with the line of each by its name."""

    version: str | None
    placeholders: tuple[Placeholder, ...] = ()
    # member → (who may issue it, its name template)
    singles: Mapping[str, tuple[str, str | None]] = field(default_factory=dict)
    lines: Mapping[str, int] = field(default_factory=dict)


# ── words ────────────────────────────────────────────────────────────────────


def _spellings(key: str) -> tuple[str, ...]:
    return tuple(word.strip() for word in t(key).split("|"))


def _norm(text: str) -> str:
    return " ".join(text.translate(_DASHES).casefold().split())


def _reading(prefix: str, names: Mapping[str, str]) -> dict[str, str]:
    """{a word in any language, normalised: its meaning} for the keys ``<prefix><name>``."""
    out: dict[str, str] = {}
    for language in LANGUAGES:
        with use_locale(language):
            for meaning, name in names.items():
                for word in _spellings(prefix + name):
                    out[_norm(word)] = meaning
    return out


def _word(key: str) -> str:
    """How it is written in the reader's language."""
    return _spellings(key)[0]


def member_word(member: str) -> str:
    return MEMBER_WORDS.get(member, (member,))[0]


def route_word(route: str) -> str:
    return _word(f"tpl_doc_route_{_ROUTE_WORDS[route]}") if route in _ROUTE_WORDS else route


def _shown(value: str) -> str:
    return value if len(value) <= _SHOWN else value[: _SHOWN - 1] + "…"


# ── versions ─────────────────────────────────────────────────────────────────


def _digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:8]


def template_version(template: BundleTemplate) -> str:
    return _digest(template.name, template.kind, template.visibility, template.description, template.description_en,
                   dump_members(template.members))


def placeholders_version(items: Sequence[Placeholder]) -> str:
    return _digest(dump_placeholders(items))


def singles_version(singles: Mapping[str, tuple[str, str | None]]) -> str:
    return _digest(json.dumps(sorted((m, who, name) for m, (who, name) in singles.items()), ensure_ascii=False))


# ── writing ──────────────────────────────────────────────────────────────────


def _description_lines(head: str, text: str) -> list[str]:
    first, *rest = text.split("\n")
    return [f"{head}: {first}".rstrip(), *(f"  {line}" if line else "" for line in rest)]


def _table(rows: Sequence[tuple[str, str, str | None]]) -> list[str]:
    first = max((len(row[0]) for row in rows), default=0)
    second = max((len(row[1]) for row in rows), default=0)
    return [f"{a:<{first}} | {b:<{second}} | {c or ''}".rstrip() for a, b, c in rows]


def _comments(key: str, **params: str) -> list[str]:
    return [f"# {line}" for line in t(key, **params).split("\n")]


def _who_word(visibility: str) -> str:
    return _word(f"tpl_doc_who_{_VISIBILITY_WORDS[visibility]}")


def write_template(template: BundleTemplate, relays: Sequence[str], *, version: bool = True) -> str:
    """The whole template. *relays*: their names, for the comment that lists the routes."""
    routes = [route_word(ROUTE_DIRECT), *(ROUTE_RELAY_PREFIX + name for name in relays[:3]),
              *(route_word(route) for route in (ROUTE_RELAYS, ROUTE_INTERNAL, ROUTE_EXTERNAL))]
    head = {name: _word(f"tpl_doc_field_{name}") for name in _FIELDS}
    lines = [
        *_comments("tpl_doc_help_template", members=", ".join(member_word(m) for m in MEMBERS), routes=", ".join(routes)),
        f"{head['name']}: {template_title(template)}",
        *([f"{head['version']}: {template_version(template)}"] if version else []),
        f"{head['kind']}: {_word(f'tpl_doc_kind_{_KIND_WORDS[template.kind]}')}",
        f"{head['visibility']}: {_who_word(template.visibility)}",
        *_description_lines(head["description"], template.description),
        *_description_lines(head["description_en"], template.description_en),
        "",
        *_table([(member_word(m.member), route_word(m.route), m.name) for m in template.members]),
    ]
    return "\n".join(lines).rstrip() + "\n"


def write_placeholders(items: Sequence[Placeholder]) -> str:
    lines = [*_comments("tpl_doc_help_placeholders"),
             f"{_word('tpl_doc_field_version')}: {placeholders_version(items)}", ""]
    for ph in items:
        lines.append(f"{ph.name} = {ph.value}".rstrip())
        lines += [f"{ph.name}@{server} = {value}".rstrip() for server, value in sorted(ph.per_server.items())]
    return "\n".join(lines).rstrip() + "\n"


def write_singles(singles: Mapping[str, tuple[str, str | None]]) -> str:
    rows = [(member_word(member), _who_word(singles[member][0]), singles[member][1]) for member in MEMBERS if member in singles]
    return "\n".join([*_comments("tpl_doc_help_singles"),
                      f"{_word('tpl_doc_field_version')}: {singles_version(singles)}", "", *_table(rows)]) + "\n"


# ── reading ──────────────────────────────────────────────────────────────────


def decode(data: bytes) -> str:
    """The text of a file: UTF-8, UTF-16 with its mark, or what an old Windows editor writes."""
    if len(data) > FILE_MAX_BYTES:
        raise TemplateError("the file is too large", key="tpl_doc_err_file_size", params={"max": FILE_MAX_BYTES // 1024})
    encodings = ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1251")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" not in text:
            return text
    raise TemplateError("the file is not text", key="tpl_doc_err_file_encoding")


def _lines(text: str) -> list[str]:
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")


class _Reader:
    """The problems of one document, and the header both kinds of document share."""

    def __init__(self) -> None:
        self.problems: list[Problem] = []

    def wrong(self, line: int | None, key: str, **params: object) -> None:
        if len(self.problems) < PROBLEMS_MAX:
            self.problems.append(Problem(TemplateError(key, key=key, params=params), line))

    def choice(self, line: int, field_name: str, value: str, words: Mapping[str, str], known: Sequence[str]) -> str | None:
        """The meaning of *value*, one of *words*."""
        found = words.get(_norm(value))
        if found is None:
            self.wrong(line, "tpl_doc_err_value", field=field_name, value=_shown(value), known=", ".join(known))
        return found

    def member(self, line: int, value: str) -> str | None:
        found = _MEMBER_OF.get(re.sub(r"[ _]+", "-", _norm(value)))
        if found is None:
            self.wrong(line, "tpl_doc_err_member", value=_shown(value), known=", ".join(member_word(m) for m in MEMBERS))
        return found


def _head(line: str) -> tuple[str, str] | None:
    """(the word before the first colon, what follows), None without a colon."""
    word, colon, value = line.partition(":")
    return (_norm(word), value.strip()) if colon else None


def _starts_with_member(line: str) -> bool:
    return _norm(line).partition(" ")[0] in _MEMBER_OF


def _dedent(line: str) -> str:
    return line[1:] if not line[1:2].isspace() else line[2:]


def parse_template(text: str) -> tuple[TemplateDoc, list[Problem]]:
    """The document and everything that is wrong with how it is written."""
    fields = _reading("tpl_doc_field_", {name: name for name in _FIELDS})
    kinds = _reading("tpl_doc_kind_", _KIND_WORDS)
    who = _reading("tpl_doc_who_", _VISIBILITY_WORDS)
    routes = _reading("tpl_doc_route_", _ROUTE_WORDS)
    read = _Reader()
    values: dict[str, str | None] = {}
    lines: dict[str, int] = {}
    members: list[TemplateMember] = []
    member_lines: list[int] = []
    described: list[str] | None = None  # the lines of the description being read
    blank = 0  # empty lines since its last one
    descriptions: dict[str, list[str]] = {}
    for no, raw in enumerate(_lines(text), start=1):
        line, body = raw.rstrip(), raw.strip()
        if not body:
            blank += 1
            continue
        if described is not None and line[0].isspace():
            described += [*[""] * blank, _dedent(line)]
            blank = 0
            continue
        if body.startswith("#"):
            continue
        head = _head(body)
        name = fields.get(head[0]) if head is not None else None
        if head is not None and name is not None:
            described, blank = None, 0
            if name in lines:
                read.wrong(no, "tpl_doc_err_twice", field=_shown(body.partition(":")[0].strip()), first=lines[name])
                continue
            lines[name] = no
            if name in ("description", "description_en"):
                described = descriptions[name] = [head[1]]
            elif name == "kind":
                values[name] = read.choice(no, _word("tpl_doc_field_kind"), head[1], kinds,
                                           [_word(f"tpl_doc_kind_{w}") for w in _KIND_WORDS.values()])
            elif name == "visibility":
                values[name] = read.choice(no, _word("tpl_doc_field_visibility"), head[1], who,
                                           [_who_word(v) for v in _VISIBILITY_WORDS])
            else:
                values[name] = head[1]
        elif "|" in body or _starts_with_member(body):
            described, blank = None, 0
            made = _member_line(read, no, body, routes)
            if made is not None:
                members.append(made)
                member_lines.append(no)
        elif described is not None and not blank:
            described.append(line)
        elif head is not None:
            read.wrong(no, "tpl_doc_err_field", value=_shown(body.partition(":")[0].strip()),
                       known=", ".join(_word(f"tpl_doc_field_{f}") for f in _FIELDS))
        else:
            read.wrong(no, "tpl_doc_err_line", value=_shown(body))
    if "name" not in lines:  # half of a message Telegram split: its lines would be all the keys there are
        read.wrong(None, "tpl_doc_err_whole", field=_word("tpl_doc_field_name"))
    texts = {name: normalize_description("\n".join(parts)) for name, parts in descriptions.items()}
    return TemplateDoc(
        name=values.get("name"), version=values.get("version"), kind=values.get("kind"), visibility=values.get("visibility"),
        description=texts.get("description"), description_en=texts.get("description_en"),
        members=tuple(members), lines=lines, member_lines=tuple(member_lines),
    ), read.problems


def _member_line(read: _Reader, no: int, body: str, routes: Mapping[str, str]) -> TemplateMember | None:
    parts = [part.strip() for part in body.split("|", 2)]
    if len(parts) < 2:
        read.wrong(no, "tpl_doc_err_columns", value=_shown(body))
        return None
    member = read.member(no, parts[0])
    asked = _norm(parts[1])
    relay = _RELAY_RE.match(asked)
    route = ROUTE_RELAY_PREFIX + relay.group(1) if relay else routes.get(asked)
    if route is None or not route_ok(route):
        read.wrong(no, "tpl_doc_err_route", value=_shown(parts[1]),
                   known=", ".join([*(route_word(r) for r in _ROUTE_WORDS), ROUTE_RELAY_PREFIX + "…"]))
        return None
    if member is None:
        return None
    return TemplateMember(member, route, (parts[2] or None) if len(parts) == 3 else None)


def _version_line(body: str) -> str | None:
    """The value of a ``версия: …`` line, else None."""
    head = _head(body)
    if head is None or _reading("tpl_doc_field_", {"version": "version"}).get(head[0]) is None:
        return None
    return head[1]


def parse_placeholders_doc(text: str) -> tuple[SettingsDoc, list[Problem]]:
    """``имя = значение`` and ``имя@сервер = значение``: ALL the placeholders, in this order."""
    read = _Reader()
    version: str | None = None
    values: dict[str, str] = {}
    servers: dict[str, dict[str, str]] = {}
    lines: dict[str, int] = {}
    for no, raw in enumerate(_lines(text), start=1):
        body = raw.strip()
        if not body or body.startswith("#"):
            continue
        said = _version_line(body)
        if said is not None:
            version = said
            continue
        match = _PLACEHOLDER_LINE_RE.match(body)
        if match is None:
            read.wrong(no, "tpl_doc_err_placeholder", value=_shown(body))
            continue
        name, server, value = match.group(1).strip("{}"), match.group(2), match.group(3)
        if name not in lines and len(lines) >= PLACEHOLDERS_MAX:
            read.wrong(no, "tpl_err_ph_many", max=PLACEHOLDERS_MAX)
            break
        own = servers.setdefault(name, {})
        if (name in values) if server is None else (server in own):
            read.wrong(no, "tpl_doc_err_twice", field=_shown(name if server is None else f"{name}@{server}"), first=lines[name])
            continue
        lines.setdefault(name, no)
        if server is None:
            values[name] = value
        elif value:
            own[server] = value
    if version is None:
        read.wrong(None, "tpl_doc_err_whole", field=_word("tpl_doc_field_version"))
    items = tuple(Placeholder(name, values.get(name, ""), servers[name]) for name in lines)
    return SettingsDoc(version, placeholders=items, lines=lines), read.problems


def parse_singles_doc(text: str) -> tuple[SettingsDoc, list[Problem]]:
    """``ключ | кому доступен | имя``; a key type that is not there stays as it is."""
    who = _reading("tpl_doc_who_", _VISIBILITY_WORDS)
    read = _Reader()
    version: str | None = None
    singles: dict[str, tuple[str, str | None]] = {}
    lines: dict[str, int] = {}
    for no, raw in enumerate(_lines(text), start=1):
        body = raw.strip()
        if not body or body.startswith("#"):
            continue
        said = _version_line(body)
        if said is not None:
            version = said
            continue
        parts = [part.strip() for part in body.split("|", 2)]
        if len(parts) < 2:
            read.wrong(no, "tpl_doc_err_single", value=_shown(body))
            continue
        member = read.member(no, parts[0])
        seen = read.choice(no, _word("tpl_doc_field_visibility"), parts[1], who, [_who_word(v) for v in _VISIBILITY_WORDS])
        if member is None or seen is None:
            continue
        if member in lines:
            read.wrong(no, "tpl_doc_err_twice", field=member_word(member), first=lines[member])
            continue
        lines[member] = no
        singles[member] = (seen, (parts[2] or None) if len(parts) == 3 else None)
    if version is None:
        read.wrong(None, "tpl_doc_err_whole", field=_word("tpl_doc_field_version"))
    return SettingsDoc(version, singles=singles, lines=lines), read.problems


# ── a document over what is stored ───────────────────────────────────────────


def _kept(old: str | None, new: str | None) -> str | None:
    """*old* when *new* is the same name but for the spaces around it, which a document drops."""
    return old if old is not None and new is not None and old.strip() == new else new


def apply_document(doc: TemplateDoc, old: BundleTemplate | None) -> BundleTemplate:
    """The template *doc* asks for: *old* with its fields, or a new one (id 0) that only the
    admins see unless it says otherwise. What was not changed stays exactly as it is stored,
    so a document sent back untouched changes nothing."""
    base = old if old is not None else BundleTemplate(id=0, name="", kind="extended", members=(), visibility="admins")
    names = {(m.member, m.route): m.name for m in base.members}
    name = base.name if doc.name is None else " ".join(doc.name.split())
    if base.unnamed and name.casefold() in titles_of(base):
        name = base.name  # «Базовая» is what an unnamed one is called, not a name of its own

    def text(new: str | None, stored: str) -> str:
        return stored if new is None or new == normalize_description(stored) else new

    return replace(
        base, name=name, kind=doc.kind or base.kind, visibility=doc.visibility or base.visibility,
        description=text(doc.description, base.description), description_en=text(doc.description_en, base.description_en),
        members=tuple(replace(m, name=_kept(names.get((m.member, m.route)), m.name)) for m in doc.members),
    )


# ── was → now ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Change:
    """*what*: ``field`` (*name*: its field), ``added`` / ``removed`` / ``renamed`` (*name*: the key
    as the document writes it) or ``order`` (*new*: the keys in their new order)."""

    what: str
    name: str = ""
    old: str = ""
    new: str = ""


def _slot(member: TemplateMember) -> str:
    return f"{member_word(member.member)} | {route_word(member.route)}"


def template_changes(old: BundleTemplate, new: BundleTemplate) -> list[Change]:
    """What saving *new* over *old* changes, in the order of the document."""
    out: list[Change] = []
    if old.name != new.name:
        out.append(Change("field", "name", template_title(old), template_title(new)))
    if old.kind != new.kind:
        out.append(Change("field", "kind", *(_word(f"tpl_doc_kind_{_KIND_WORDS[tpl.kind]}") for tpl in (old, new))))
    if old.visibility != new.visibility:
        out.append(Change("field", "visibility", _who_word(old.visibility), _who_word(new.visibility)))
    if old.description != new.description:
        out.append(Change("field", "description", old.description, new.description))
    if old.description_en != new.description_en:
        out.append(Change("field", "description_en", old.description_en, new.description_en))
    was = {(m.member, m.route): m for m in old.members}
    now = {(m.member, m.route): m for m in new.members}
    out += [Change("removed", _slot(m), old=m.name or "") for slot, m in was.items() if slot not in now]
    out += [Change("added", _slot(m), new=m.name or "") for slot, m in now.items() if slot not in was]
    out += [Change("renamed", _slot(m), was[slot].name or "", m.name or "") for slot, m in now.items()
            if slot in was and was[slot].name != m.name]
    if [slot for slot in was if slot in now] != [slot for slot in now if slot in was]:
        out.append(Change("order", new="\n".join(_slot(m) for m in new.members)))
    return out


def placeholder_changes(old: Sequence[Placeholder], new: Sequence[Placeholder]) -> list[Change]:
    def flat(items: Sequence[Placeholder]) -> dict[str, str]:
        out: dict[str, str] = {}
        for ph in items:
            out[ph.name] = ph.value
            out |= {f"{ph.name}@{server}": value for server, value in sorted(ph.per_server.items())}
        return out

    was, now = flat(old), flat(new)
    out = [Change("removed", name, old=value) for name, value in was.items() if name not in now]
    out += [Change("added", name, new=value) for name, value in now.items() if name not in was]
    out += [Change("renamed", name, was[name], value) for name, value in now.items() if name in was and was[name] != value]
    if [ph.name for ph in old if ph.name in now] != [ph.name for ph in new if ph.name in was]:
        out.append(Change("order", new="\n".join(ph.name for ph in new)))
    return out


def single_changes(
    old: Mapping[str, tuple[str, str | None]], new: Mapping[str, tuple[str, str | None]]
) -> list[Change]:
    out: list[Change] = []
    for member in MEMBERS:
        was, now = old.get(member), new.get(member)
        if was is None or now is None:
            continue
        if was[0] != now[0]:
            out.append(Change("field", member_word(member), _who_word(was[0]), _who_word(now[0])))
        if was[1] != now[1]:
            out.append(Change("renamed", member_word(member), was[1] or "", now[1] or ""))
    return out

