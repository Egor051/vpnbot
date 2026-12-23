"""What a root helper, the relay agent or a deploy script said — in the reader's language.

Those programs answer in English, and the answer used to land in a Russian message as it
was. Everything a user sees of such an answer goes through this module now:

    h(say(reply.error))            the phrase, HTML-escaped by the caller as before
    say_code("packages_step", s)   a state, a step or a reason
    say_document(plan)             a text of many lines for a <pre> block: line by line

**A code first.** The helper sends ``msg`` and ``args`` next to the English text
(``service_text`` reads them), and the phrase is ``svc_<msg>`` of i18n/service_ru.py.

**Then the text.** A relay whose agent is older than the codes sends the text alone. The
English catalogue holds the helpers' own templates, so ``recognise`` finds the template
the text was made from, and with it the code and the arguments. The same way an answer
that passed through another program, a log line or the database is still understood.

**Nothing is lost.** What the bot does not know — a phrase of a helper newer than the bot,
the output of apt, git, nginx, Cloudflare — is not shown as it is and not dropped: the
reader gets a cause in their language (a hint for the usual errors, else a general
phrase), and the source text travels with it, between two marks, to the end of the
message: «Технические подробности», a collapsed block (bot/details.py puts it there when
the message is sent).

In the English interface the helper's text is shown as it is.

The input is another host's: every length, depth and count here has a limit, and a text is
matched by plain searches of its literal parts, so no answer can make it slow.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import SupportsIndex

from i18n import resolve_locale, service_en, t
from utils.redact import redact_text

# Around a source text inside a phrase: from the private use area, so neither a helper nor
# html.escape produces them. bot/details.py is the reader.
DETAILS_OPEN = "\ue000"
DETAILS_CLOSE = "\ue001"
DETAILS_SPLIT = "\ue002"  # between the block's title and the source text

# Before a code that is a key of the bot's own error (services/errors.py), not of a helper's
# phrase: :func:`error_said`. No answer can send it (_CODE).
_OWN = "!"

_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ARG_NAME = re.compile(r"[a-z_][a-z0-9_]{0,31}")
_FIELD = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_MAX_ARGS = 24
_MAX_ARG_CHARS = 2000
_MAX_DEPTH = 4
_MAX_LINES = 400
_MAX_JOINED = 4
_MAX_PHRASE_CHARS = 4000
_MAX_SOURCE_CHARS = 1500
# A template with fewer letters of its own fits almost any text («{path}: {exc}»).
_MIN_LETTERS = 4
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")
_BUTTON = re.compile(r"«[^»]*»")  # a helper names the bot's buttons in Russian
# Two English words in a row — a phrase, not a name, a path or an option.
_PROSE = re.compile(r"(?<![\w./=:-])[A-Za-z][a-z']+[,;:]? [a-z][a-z']+(?![\w/=-]|\.\w)")
# One plain English word, and the name of a Python error: enough for an answer as a whole.
_WORD = re.compile(r"(?<![\w./=:@$-])[A-Za-z]?[a-z]{2,}(?![\w/=@$-]|\.\w)")
_ERROR_NAME = re.compile(r"\b[A-Z][A-Za-z]+(?:Error|Expired|Exception)\b")
# Arguments that are commands and names on purpose: shown as they are.
_VERBATIM = frozenset({"cmd", "argv", "command", "remedy", "unit", "units", "path", "paths", "file", "files", "names", "name"})
# An argument that is a state rather than a word of the phrase → its group of codes.
_STATE_ARGS = {"state": "unit_state", "unit_state": "unit_state", "active": "unit_state", "dkms": "dkms_state",
               "kind": "proof_kind"}
# The parameters of a service error that hold what a helper or another program said. The
# others are names, numbers and what the admin typed: never taken for a phrase.
_SAID_PARAMS = frozenset({"error", "detail", "reason", "rollback", "summary", "why", "message", "output"})

# Errors of other programs met often enough to name the cause and the first thing to do:
# what the text has → say_hint_<name>. The first match wins.
_HINTS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(pattern, re.IGNORECASE), name) for pattern, name in (
    (r"no space left on device|disk quota exceeded|enough free space", "disk_full"),
    (r"could not get lock|dpkg frontend lock|is another process using it", "apt_lock"),
    (r"dpkg was interrupted", "dpkg_interrupted"),
    (r"unmet dependencies|held broken packages", "apt_conflict"),
    (r"could not resolve|temporary failure (?:in name resolution|resolving)|name or service not known"
     r"|no address associated with hostname", "no_dns"),
    (r"too many (?:certificates|requests)|rate ?limit", "acme_limit"),
    (r"invalid (?:access|api) token|authentication error|unable to authenticate request", "cloudflare_auth"),
    (r"\[emerg\]|nginx: configuration file .{1,200} test failed", "nginx_config"),
    (r"cannot allocate memory|out of memory|oom-kill", "no_memory"),
    (r"connection ?refused", "refused"),
    (r"network is unreachable|no route to host", "no_route"),
    (r"timed? ?out", "timeout"),
    (r"permission ?(?:denied|error)|operation not permitted", "permission"),
    (r"no such file or directory|command not found|FileNotFoundError", "no_file"),
    (r"control process exited with error code|failed to start|start request repeated too quickly", "unit_failed"),
    (r"\b50[0234]\b.{0,30}(?:bad gateway|unavailable|time-?out|internal server error)", "http_5xx"),
))


class ServiceText(str):
    """An answer's English text with its code and arguments.

    It is the plain text for everyone who does not ask: logs, the audit, a comparison.
    ``str()`` and a slice keep the code, because callers cut an error to a length
    (``reply.error[:300]``) and pass it through an exception (``str(exc)``)."""

    msg: str
    args: Mapping[str, object]

    def __new__(cls, text: str, msg: str = "", args: Mapping[str, object] | None = None) -> ServiceText:
        self = super().__new__(cls, text)
        self.msg = msg
        self.args = args or {}
        return self

    def __str__(self) -> str:
        return self

    def __getitem__(self, key: SupportsIndex | slice) -> str:
        part = super().__getitem__(key)
        return ServiceText(part, self.msg, self.args) if isinstance(key, slice) else part


# ── reading an answer ────────────────────────────────────────────────────────
def _message(msg: object, args: object, depth: int = 0) -> tuple[str, dict[str, object]]:
    """A checked ``msg`` / ``args`` pair; junk is dropped, never fatal."""
    if not isinstance(msg, str) or not _CODE.fullmatch(msg):
        return "", {}
    clean: dict[str, object] = {}
    if isinstance(args, Mapping):
        for name, value in list(args.items())[:_MAX_ARGS]:
            said = _argument(value, depth)
            if isinstance(name, str) and _ARG_NAME.fullmatch(name) and said is not None:
                clean[name] = said
    return msg, clean


def _argument(value: object, depth: int) -> str | None:
    """A phrase, a text or a number; None for the rest — the phrase then does not fill and its
    English text is used, rather than a sentence with a hole."""
    if isinstance(value, Mapping) and depth < _MAX_DEPTH:  # a phrase inside a phrase: {"text", "msg", "args"}
        msg, args = _message(value.get("msg"), value.get("args"), depth + 1)
        return ServiceText(str(value.get("text") or "")[:_MAX_ARG_CHARS], msg, args)
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    return str(value)[:_MAX_ARG_CHARS]


def service_text(record: Mapping[str, object], key: str = "text") -> ServiceText:
    """The text *key* of a helper's JSON with its code: ``msg``/``args`` next to ``text`` and
    ``message``, ``<key>_msg``/``<key>_args`` next to any other key."""
    raw = record.get(key)
    prefix = "" if key in ("text", "message") else f"{key}_"
    if not isinstance(raw, str) or not raw:
        return ServiceText("")  # a code without its text is left over from an earlier answer
    if isinstance(raw, ServiceText):
        return raw  # an answer the bot made itself, in the place of a relay's
    msg, args = _message(record.get(f"{prefix}msg"), record.get(f"{prefix}args"))
    return ServiceText(raw, msg, args)


def error_said(exc: BaseException) -> ServiceText:
    """A service's error as a text for another error or a report: ``str(exc)`` for the log and
    the audit, the error's own catalogue string for the reader."""
    key, params = getattr(exc, "key", None), getattr(exc, "params", None)
    return ServiceText(str(exc), f"{_OWN}{key}" if key else "", params if isinstance(params, Mapping) else None)


def service_texts(record: Mapping[str, object], key: str) -> list[ServiceText]:
    """A list of texts with its codes: ``<key>_msgs`` holds one ``{msg, args}`` (or null) per text."""
    raw, codes = record.get(key), record.get(f"{key}_msgs")
    if not isinstance(raw, list):
        return []
    listed = codes if isinstance(codes, list) and len(codes) == len(raw) else [None] * len(raw)
    out = []
    for text, code in list(zip(raw, listed, strict=True))[:_MAX_LINES]:
        msg, args = _message(code.get("msg"), code.get("args")) if isinstance(code, Mapping) else ("", {})
        out.append(ServiceText(str(text), msg, args))
    return out


# ── recognising a text without a code ────────────────────────────────────────
_Template = tuple[str, tuple[str, ...], tuple[str, ...]]  # the code, its literal parts, the names between them


@lru_cache(maxsize=1)
def _templates() -> tuple[dict[str, list[_Template]], list[_Template]]:
    """The English phrases, the most specific first: by their first character, and those
    that begin with an argument."""
    found: list[tuple[int, _Template]] = []
    for key, text in service_en.PHRASES.items():
        pieces = _FIELD.split(text.strip().replace("{{", "\x01").replace("}}", "\x02"))
        literals = tuple(p.replace("\x01", "{").replace("\x02", "}") for p in pieces[::2])
        letters = sum(c.isalpha() for literal in literals for c in literal)
        if letters >= _MIN_LETTERS or len(literals) == 1:
            found.append((letters, (key.removeprefix("svc_"), literals, tuple(pieces[1::2]))))
    found.sort(key=lambda item: -item[0])
    by_first: dict[str, list[_Template]] = {}
    open_start: list[_Template] = []
    for _, template in found:
        start = template[1][0]
        (by_first.setdefault(start[0], []) if start else open_start).append(template)
    return by_first, open_start


def _match(literals: Sequence[str], names: Sequence[str], text: str) -> dict[str, object] | None:
    """*text* as a template's arguments: the literal parts in order, each at its first place."""
    if not names:
        return {} if text == literals[0] else None
    first, last = literals[0], literals[-1]
    if not text.startswith(first) or not text.endswith(last) or len(text) < len(first) + len(last):
        return None
    end = len(text) - len(last)
    at = len(first)
    values = []
    for literal in literals[1:-1]:
        found = text.find(literal, at, end)
        if found < 0:
            return None
        values.append(text[at:found])
        at = found + len(literal)
    values.append(text[at:end])
    args: dict[str, object] = {}
    for name, value in zip(names, values, strict=True):
        if args.setdefault(name, value) != value:
            return None
    return args


@lru_cache(maxsize=256)
def recognise(text: str) -> ServiceText | None:
    """The phrase *text* was made from, or None. *text*: one phrase, without outer spaces."""
    if not text or len(text) > _MAX_PHRASE_CHARS:
        return None
    by_first, open_start = _templates()
    best: tuple[int, ServiceText] | None = None
    for group in (by_first.get(text[0], ()), open_start):
        for code, literals, names in group:
            args = _match(literals, names, text)
            if args is not None:
                own = sum(map(len, literals))
                if best is None or own > best[0]:
                    best = own, ServiceText(text, code, args)
                break
    return best[1] if best is not None else None


# ── saying it ────────────────────────────────────────────────────────────────
def _translated() -> bool:
    """Whether the reader's language is not the helpers' own."""
    return resolve_locale() != "en"


def _is_foreign(text: str) -> bool:
    """An English phrase, not a name, a number, a path — and not a text of the bot's own."""
    own = _BUTTON.sub("", text)
    return bool(_PROSE.search(own)) and not _CYRILLIC.search(own)


@lru_cache(maxsize=1)
def _kept() -> frozenset[str]:
    """The terms that stay English in the Russian interface (i18n/keep_english.txt), lower-cased."""
    lines = Path(service_en.__file__).with_name("keep_english.txt").read_text(encoding="utf-8").splitlines()
    return frozenset(word.lower() for line in lines if not line.startswith("#") for word in line.split())


def _is_english(text: str) -> bool:
    """Whether an answer as a whole is in English: one word outside the kept terms is enough
    here («failed»), while an argument can be a name (:func:`_is_foreign`)."""
    own = _BUTTON.sub("", text)
    if _CYRILLIC.search(own):
        return False
    return bool(_ERROR_NAME.search(own)) or any(word.lower() not in _kept() for word in _WORD.findall(own))


def _hint(text: str) -> str:
    for pattern, name in _HINTS:
        if pattern.search(text[:_MAX_PHRASE_CHARS]):
            return t(f"say_hint_{name}")
    return ""


class _Sources(list[str]):
    """The source texts a phrase stands for, each once."""

    def keep(self, text: str) -> None:
        if text and text not in self:
            self.append(text)


def _fill(msg: str, args: Mapping[str, object], sources: _Sources | None, depth: int) -> str | None:
    """``svc_<msg>`` with its arguments in the reader's language; None when the bot does not
    know the code or an argument is missing. *sources* None: other programs' texts stay in place."""
    if msg.startswith(_OWN):
        key = msg.removeprefix(_OWN)
        said_args = {name: _said_argument(name, value, sources, depth) if name in _SAID_PARAMS and isinstance(value, str)
                     else value for name, value in args.items()}
        return t(key, **said_args) if t(key) != key else None
    key = f"svc_{msg}"
    template = t(key)  # t() returns the key itself for a phrase it does not know
    if template == key:
        return None
    pieces = _FIELD.split(template.replace("{{", "\x01").replace("}}", "\x02"))
    said = pieces[0]
    for name, after in zip(pieces[1::2], pieces[2::2], strict=True):
        if name not in args:
            return None
        value = _said_argument(name, args[name], sources, depth)
        # A phrase that starts a sentence gets a capital letter.
        said += (value[:1].upper() + value[1:] if said.endswith((". ", "! ", "? ")) else value) + after
    return said.replace("\x01", "{").replace("\x02", "}")


def _said_argument(name: str, value: object, sources: _Sources | None, depth: int) -> str:
    text = value if isinstance(value, str) else str(value)
    group = _STATE_ARGS.get(name)
    if group is not None and (state := t(f"say_{group}_{text}")) != f"say_{group}_{text}":
        return state
    if depth < _MAX_DEPTH and (known := _known(text, sources, depth + 1)) is not None:
        return known
    if sources is None or name in _VERBATIM or not _is_foreign(text):
        return text
    sources.keep(text)
    return _spaced(text, _hint(text) or t("say_see_details"))


def _known_phrase(text: str, sources: _Sources | None, depth: int) -> str | None:
    """One phrase without a code, found by its text; None when the bot does not know it."""
    found = recognise(text.strip())
    said = _fill(found.msg, found.args, sources, depth) if found is not None else None
    return _spaced(text, said) if said is not None else None


def _known(value: str, sources: _Sources | None, depth: int) -> str | None:
    """*value* in the reader's language, or None when the bot knows nothing in it."""
    if isinstance(value, ServiceText) and value.msg:
        said = _fill(value.msg, value.args, sources, depth)
        if said is not None:
            return _spaced(str.__str__(value), said)
    text = str.__str__(value)
    separator = next((mark for mark in ("\n", "; ") if mark in text), None)
    if separator is None:
        return _known_phrase(text, sources, depth)
    parts = text.split(separator)
    # Phrases joined into one text. A phrase that ends with an argument fits the whole of it
    # («already at or past {latest}»), so the parts go first when each is a phrase.
    if len(parts) <= _MAX_LINES and all(recognise(part.strip()) for part in parts):
        each = [_known_phrase(part, sources, depth) for part in parts]
        if None not in each:
            return separator.join(said for said in each if said is not None)
    said = _known_phrase(text, sources, depth)
    return said if said is not None else _known_parts(parts, separator, sources, depth)


def _known_parts(parts: Sequence[str], separator: str, sources: _Sources | None, depth: int) -> str | None:
    """Phrases joined into one text («a; b; c», lines): each by itself, when at least one is
    known. A phrase can have the separator inside, so the longest known run of parts goes first."""
    if len(parts) > _MAX_LINES:
        return None
    out: list[str] = []
    kept = _Sources() if sources is not None else None
    any_known = False
    at = 0
    while at < len(parts):
        for end in range(min(len(parts), at + _MAX_JOINED), at, -1):
            text = separator.join(parts[at:end])
            said = _known_phrase(text, kept, depth) if text.strip() else None
            if said is not None:
                any_known = True
                out.append(said)
                at = end
                break
        else:
            part = parts[at]
            if kept is not None and _is_foreign(part):
                kept.keep(part.strip())
                part = _spaced(part, _hint(part) or t("say_see_details"))
            out.append(part)
            at += 1
    if not any_known:
        return None
    if sources is not None:
        for source in kept or ():
            sources.keep(source)
    return separator.join(out)


def _spaced(source: str, said: str) -> str:
    """*said* with the outer spaces of *source* («  - …» of a list, « (…)» of a tail)."""
    body = source.strip()
    if not body:
        return said
    lead = source[: len(source) - len(source.lstrip())]
    return f"{lead}{said.strip()}{source[len(source.rstrip()):]}"


def with_source(phrase: str, sources: Iterable[str]) -> str:
    """*phrase* carrying the source texts to the message's collapsed block (bot/details.py)."""
    text = "\n".join(s for s in (redact_text(source).strip() for source in sources) if s)
    if not text:
        return phrase
    if len(text) > _MAX_SOURCE_CHARS:  # the cause of a failure is usually at the end
        text = f"…{text[-_MAX_SOURCE_CHARS:]}"
    text = text.replace(DETAILS_OPEN, "").replace(DETAILS_CLOSE, "").replace(DETAILS_SPLIT, "")
    # The title goes along: the message can be sent after the reader's language is no longer set.
    return f"{phrase}{DETAILS_OPEN}{t('say_details_title')}{DETAILS_SPLIT}{text}{DETAILS_CLOSE}"


def say(value: object, *, general: str = "") -> str:
    """*value* — what a helper said — for a message in the reader's language.

    Plain text without secrets: the caller escapes it, as it did the English one. *general*: what to say
    when the bot does not know the phrase and no hint fits (a context can be more exact than
    the common «сервер ответил ошибкой»)."""
    text = value if isinstance(value, str) else "" if value is None else str(value)
    if not _translated() or not text.strip():
        # In English a helper's text is shown as it is; the bot's own error is Russian in the log.
        own = isinstance(text, ServiceText) and text.msg.startswith(_OWN)
        return redact_text((own and _known(text, None, 0)) or str.__str__(text))
    sources = _Sources()
    said = _known(text, sources, 0)
    if said is None:
        plain = str.__str__(text)
        if not _is_english(plain):
            return redact_text(plain)
        said = _hint(plain) or general or t("say_unknown")
        sources = _Sources([plain])
    return with_source(redact_text(said), sources)


def say_all(values: Iterable[object], separator: str = "; ") -> str:
    """Several answers in a row, each said by itself."""
    return separator.join(say(value) for value in values)


def say_sentence(value: object, *, general: str = "") -> str:
    """:func:`say` for a line of its own: with a capital letter."""
    said = say(value, general=general)
    return said[:1].upper() + said[1:]


def said_params(params: Mapping[str, object]) -> dict[str, object]:
    """The parameters of a service error (services/errors.py), ready for ``t(key, **params)``."""
    return {name: say(value) if name in _SAID_PARAMS and isinstance(value, str) else value for name, value in params.items()}


def say_code(group: str, code: object) -> str:
    """A state, a step or a reason (``say_<group>_<code>``). One the bot does not know is
    «неизвестно», with the code itself in the technical details."""
    raw = str(code or "").strip()
    name = re.sub(r"[^a-z0-9]+", "_", raw.lower())[:64]
    key = f"say_{group}_{name}"
    said = t(key)
    if said != key:
        return said
    return with_source(t("say_unknown_code"), [raw]) if _translated() else raw


def say_document(text: str) -> str:
    """A text of many lines — a plan, a report — for a ``<pre>`` block: every known line in the
    reader's language, the rest (a diff, a command, a config) as it is."""
    if not _translated():
        return str.__str__(text)
    whole = _fill(text.msg, text.args, None, 0) if isinstance(text, ServiceText) and text.msg else None
    if whole is not None:
        return whole
    lines = str.__str__(text).split("\n")
    if len(lines) > _MAX_LINES:
        return "\n".join([*(_line(line) for line in lines[:_MAX_LINES]), *lines[_MAX_LINES:]])
    return "\n".join(_line(line) for line in lines)


def _line(line: str) -> str:
    said = _known(line, None, 1) if line.strip() else None
    return line if said is None else said
