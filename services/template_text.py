"""What a subscription template is called and described as (docs/key-templates.md).

The admin's description is stored as TEXT with four marks, never as HTML: ``**bold**``,
``__italic__``, ``[words](https://…)`` and ``{protocols}``. They are the marks Telegram's own
clients turn into formatting while typing, so the text the bot sends out can be copied, changed
and sent back whether or not the client converts it; :func:`from_message` turns what it did
convert back into marks. ``\\`` in front of a mark keeps it a character. A mark without its
pair is a character too: a description is always shown, whatever is stored.

:func:`to_html` is the only way out, and it escapes everything it did not write itself.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from html import escape
from typing import Protocol

from i18n import resolve_locale, t, use_locale
from services.key_templates import BundleTemplate, TemplateError

DESCRIPTION_MAX = 500
# The stored text with its marks and link addresses: a bound for the reader, not a target.
DESCRIPTION_RAW_MAX = 3000
PROTOCOLS = "protocols"
LANGUAGES: tuple[str, ...] = ("ru", "en")

_SPECIAL = "\\*_[]()"
_LINK_RE = re.compile(r"\[((?:\\.|[^\[\]\\]){1,300})\]\(((?:https?|tg)://[^\s()<>]{1,500})\)", re.DOTALL)
_PLACEHOLDER_RE = re.compile(r"\{([^{}\n]{0,64})\}")


class Entity(Protocol):
    """The part of aiogram's MessageEntity this module reads."""

    type: str
    offset: int
    length: int
    url: str | None


@dataclass(frozen=True, slots=True)
class Run:
    """A piece of text under one formatting."""

    text: str
    bold: bool = False
    italic: bool = False
    url: str | None = None


# ── the title ────────────────────────────────────────────────────────────────


def template_title(template: BundleTemplate) -> str:
    """The template's name; a seeded one the admin has not named — in the reader's language."""
    return t(f"bundle_kind_{template.slug}") if template.unnamed else template.name


def titles_of(template: BundleTemplate) -> set[str]:
    """Every name *template* goes by, casefolded: another template may take none of them."""
    names = {template.name.casefold()}
    if template.unnamed:
        for language in LANGUAGES:
            with use_locale(language):
                names.add(template_title(template).casefold())
    return names


def own_description(template: BundleTemplate, language: str | None = None) -> str:
    """The admin's description in *language* (the reader's by default); '' — the automatic one."""
    return template.description_en if (language or resolve_locale()) == "en" else template.description


# ── marks ────────────────────────────────────────────────────────────────────


def _tokens(text: str) -> list[tuple[str, str]]:
    """(kind, value): ``char``, ``**``, ``__``, ``link`` (its address), ``end`` (of a link)."""
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text) and text[i + 1] in _SPECIAL:
            out.append(("char", text[i + 1]))
            i += 2
            continue
        if text.startswith(("**", "__"), i):
            out.append((text[i:i + 2], text[i:i + 2]))
            i += 2
            continue
        link = _LINK_RE.match(text, i) if text[i] == "[" else None
        if link is not None:
            out += [("link", link.group(2)), *_tokens(link.group(1)), ("end", "")]
            i = link.end()
            continue
        out.append(("char", text[i]))
        i += 1
    return out


def parse(text: str) -> tuple[Run, ...]:
    """The runs of a stored description. Never raises: an unpaired mark is text."""
    tokens = _tokens(text)
    for mark in ("**", "__"):
        places = [i for i, (kind, _) in enumerate(tokens) if kind == mark]
        if len(places) % 2:
            tokens[places[-1]] = ("char", mark)
    runs: list[Run] = []
    now = Run("")
    for kind, value in tokens:
        if kind == "char":
            if runs and replace(runs[-1], text="") == now:
                runs[-1] = replace(runs[-1], text=runs[-1].text + value)
            else:
                runs.append(replace(now, text=value))
        elif kind == "**":
            now = replace(now, bold=not now.bold)
        elif kind == "__":
            now = replace(now, italic=not now.italic)
        else:
            now = replace(now, url=value if kind == "link" else None)
    return tuple(runs)


def plain(text: str) -> str:
    """The words of a stored description without its marks."""
    return "".join(run.text for run in parse(text))


def to_html(text: str, *, protocols: str = "") -> str:
    """The description as Telegram HTML, ``{protocols}`` filled in."""
    out: list[str] = []
    for run in parse(text):
        piece = escape(run.text.replace("{" + PROTOCOLS + "}", protocols), quote=False)
        if run.italic:
            piece = f"<i>{piece}</i>"
        if run.bold:
            piece = f"<b>{piece}</b>"
        if run.url is not None:
            piece = f'<a href="{escape(run.url)}">{piece}</a>'
        out.append(piece)
    return "".join(out)


def from_message(text: str, entities: Sequence[Entity] | None) -> str:
    """The stored form of a message: its bold, italic and links as marks. Other formatting is
    dropped, its text stays. Offsets are UTF-16 units, as Telegram counts them."""
    units = text.encode("utf-16-le")
    opens: dict[int, list[str]] = {}
    closes: dict[int, list[str]] = {}
    for entity in entities or ():
        start, end = entity.offset, entity.offset + entity.length
        if not 0 <= start < end <= len(units) // 2:
            continue
        kind = str(getattr(entity.type, "value", entity.type))
        if kind in ("bold", "italic"):
            mark = "**" if kind == "bold" else "__"
            opens.setdefault(start, []).append(mark)
            closes.setdefault(end, []).insert(0, mark)
        elif kind == "text_link" and entity.url:
            url = re.sub(r"[()\s<>]", lambda m: f"%{ord(m.group(0)):02X}", entity.url)
            if re.match(r"(?:https?|tg)://", url):
                opens.setdefault(start, []).append("[")
                closes.setdefault(end, []).insert(0, f"]({url})")
    out: list[str] = []
    last = 0
    for offset in sorted({*opens, *closes}):
        out += [units[last * 2:offset * 2].decode("utf-16-le", "ignore"), *closes.get(offset, ()), *opens.get(offset, ())]
        last = offset
    out.append(units[last * 2:].decode("utf-16-le", "ignore"))
    return "".join(out)


# ── the check of a save ──────────────────────────────────────────────────────


def normalize_description(text: str) -> str:
    """The line ends, spaces and empty lines a stored description has."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ").strip()
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \xa0]+\n", "\n", text))


def clean_description(text: str) -> str:
    """*text* as it is stored; :class:`TemplateError` when it cannot be a description."""
    text = normalize_description(text)
    if any(ord(ch) < 32 and ch != "\n" for ch in text):
        raise TemplateError("a control character", key="tpl_err_desc_control")
    seen = plain(text)
    if len(seen) > DESCRIPTION_MAX or len(text) > DESCRIPTION_RAW_MAX:
        raise TemplateError("description", key="tpl_err_desc", params={"max": DESCRIPTION_MAX, "got": len(seen)})
    for token in _PLACEHOLDER_RE.findall(seen):
        if token != PROTOCOLS:
            raise TemplateError(f"unknown placeholder {{{token}}}", key="tpl_err_desc_placeholder",
                                params={"name": token, "known": "{" + PROTOCOLS + "}"})
    return text
