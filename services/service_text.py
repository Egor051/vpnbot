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

In the English interface the helper's text is shown as it is, with the names of the bot's
buttons, which the helpers know in Russian, in English.

The input is another host's: every length, depth and count here has a limit, and a text is
matched by plain searches of its literal parts, so no answer can make it slow.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from html import escape
from itertools import islice
from pathlib import Path
from typing import SupportsIndex

from i18n import en, resolve_locale, ru, service_en, t
from utils.display_time import when
from utils.redact import redact_text

# Around a source text inside a phrase: from the private use area, so neither a helper nor
# html.escape produces them. bot/details.py is the reader.
DETAILS_OPEN = "\ue000"
DETAILS_CLOSE = "\ue001"
DETAILS_SPLIT = "\ue002"  # between the block's title and the source text

_CARRIED = re.compile(f"{DETAILS_OPEN}[^{DETAILS_CLOSE}]*{DETAILS_CLOSE}")

# Before a code that is a key of the bot's own error (services/errors.py), not of a helper's
# phrase: :func:`error_said`. No answer can send it (_CODE).
_OWN = "!"

_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_ARG_NAME = re.compile(r"[a-z_][a-z0-9_]{0,31}")
_FIELD = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_MAX_ARGS = 24
_MAX_ARG_CHARS = 2000
_MAX_DEPTH = 4
_MAX_LINES = 60  # of an answer; one with more is the output of a program
_MAX_JOINED = 4
# Where a text put together of phrases is cut, the coarsest first.
_SEPARATORS = ("\n", "; ", " — ", ": ", " → ", ", ")
_MAX_PARTS = 12  # of one line put together of phrases
_MAX_PHRASE_CHARS = 4000
_MAX_SOURCE_CHARS = 1500
# A template with fewer letters of its own fits almost any text («{path}: {exc}»).
_MIN_LETTERS = 4
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")
_BUTTON = re.compile(r"«[^»]*»")  # a helper names the bot's buttons in Russian
# The same with a quote inside: «📣 Разослать «обновите ключ»». A button of a menu: «🧙 Мастер настройки → …».
_MENTION = re.compile(r"«((?:[^«»]|«[^«»]*»)*)»")
_ICON = re.compile(r"^[^\w«]+")
_BUTTON_TAIL = re.compile(r"\s*(?:\([^()]*\)|\{\w+\}| / .*)$")  # a count, a value, a second name
# Two English words in a row — a phrase, not a name, a path or an option.
_PROSE = re.compile(r"(?<![\w./=:-])[A-Za-z][a-z']+[,;:]? [a-z][a-z']+(?![\w/=-]|\.\w)")
# One plain English word, and the name of a Python error: enough for an answer as a whole.
_WORD = re.compile(r"(?<![\w./=:@$-])[A-Za-z]?[a-z]{2,}(?![\w/=@$-]|\.\w)")
_ERROR_NAME = re.compile(r"\b[A-Z][A-Za-z]+(?:Error|Expired|Exception)\b")
# Where a phrase added to another one can start: « (…)», «, …», «; …», « — …».
_PAIR = re.compile(r"[ ,;(]")
_MAX_PAIRS = 12
# The mark in front of a line of a list: «⛔ », «- », «🟢 ».
_MARK = re.compile(r"(?:[^\w\s«\"'`(\[{</.$—–]+\s+)+")
# «BLOCKING: »: a word of a phrase, never the start of an argument.
_HEADING = re.compile(r"[A-Z]{4,}: ")
# «linux-image (new) → 6.8 [security] [kernel]»: a state in brackets after a name.
_BRACKETS = re.compile(r"[(<\[][a-z]{2,12}[)>\]]")
# Arguments that are commands and names on purpose: shown as they are.
# A moment a helper says (UTC, scripts/wizard/vpn-bot-wizard-lib iso_now).
_UTC_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_VERBATIM = frozenset({"cmd", "subject", "argv", "command", "remedy", "unit", "units", "path", "paths", "file", "files", "names", "name", "entry"})
# Arguments that are one name: a text of several phrases never fits them.
_NAMES = frozenset({"cmd", "unit", "path", "file", "name", "names", "component", "domain", "dir", "service", "host", "old", "new", "tag"})
# Arguments that can hold several lines: what another program printed.
_OUTPUTS = frozenset({"out", "output", "tail", "exc", "err", "error", "errors", "detail", "text", "bad", "why", "reason", "said"})
# An argument that is a state rather than a word of the phrase → the keys of its names.
_STATE_ARGS = {"state": "say_unit_state_", "unit_state": "say_unit_state_", "active": "say_unit_state_",
               "dkms": "say_dkms_state_", "kind": "say_proof_kind_", "check": "say_check_", "scope": "say_word_",
               "purpose": "say_dns_purpose_",
               "run_state": "say_run_state_", "run_mode": "wizard_mode_",
               "rollback_reason": "wizard_rollback_reason_"}
# Several codes in one argument («hy2, subs») → their group.
_LIST_ARGS = {"cats": "category", "categories": "category"}
# The parameters of a service error that hold what a helper or another program said. The
# others are names, numbers and what the admin typed: never taken for a phrase.
_SAID_PARAMS = frozenset({"error", "detail", "reason", "rollback", "summary", "why", "message", "output"})

# Packages dpkg left half-done, as dpkg itself and vpn-pkg-update say it: «🩹 Доделать» finishes them.
_UNFINISHED = r"dpkg was interrupted|dpkg reports packages not installed or configured"
_CONFLICT = r"unmet dependencies|held broken packages"

# Errors of other programs met often enough to name the cause and the first thing to do:
# what the text has → say_hint_<name>. The first match wins.
_HINTS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(pattern, re.IGNORECASE), name) for pattern, name in (
    (r"no space left on device|disk quota exceeded|enough free space", "disk_full"),
    (r"could not get lock|dpkg frontend lock|is another process using it", "apt_lock"),
    (_UNFINISHED, "dpkg_interrupted"),
    (_CONFLICT, "apt_conflict"),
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


def coded_phrase(code: str, **args: object) -> ServiceText:
    """The phrase *code* of a helper (i18n/service_en.py), as the helper itself says it with *args*."""
    text = service_en.PHRASES[f"svc_{code}"]
    return ServiceText(text.format(**args), code, args)


def error_said(exc: BaseException) -> ServiceText:
    """A service's error as a text for another error or a report: ``str(exc)`` for the log and
    the audit, the error's own catalogue string for the reader."""
    key, params = getattr(exc, "key", None), getattr(exc, "params", None)
    return ServiceText(str(exc), f"{_OWN}{key}" if key else "", params if isinstance(params, Mapping) else None)


def said_error(exc: BaseException) -> str:
    """:func:`error_said` as plain text, for a note that is stored and shown later."""
    said = error_said(exc)
    return (said.msg and _known(said, None, 0)) or str.__str__(said)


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
# How many letters are its own, its code, its literal parts, the names between them.
_Template = tuple[int, str, tuple[str, ...], tuple[str, ...]]


@lru_cache(maxsize=1)
def _templates() -> dict[tuple[str, str], list[_Template]]:
    """The English phrases, the most specific first, by how they begin (two characters at
    most) and end (one): a text is compared only with those it can have been made from."""
    found: list[_Template] = []
    for key, text in service_en.PHRASES.items():
        pieces = _FIELD.split(text.strip().replace("{{", "\x01").replace("}}", "\x02"))
        literals = tuple(p.replace("\x01", "{").replace("\x02", "}") for p in pieces[::2])
        letters = sum(c.isalpha() for literal in literals for c in literal)
        if letters >= _MIN_LETTERS or len(literals) == 1:
            found.append((letters, key.removeprefix("svc_"), literals, tuple(pieces[1::2])))
    found.sort(key=lambda template: -template[0])
    by_ends: dict[tuple[str, str], list[_Template]] = {}
    for template in found:
        by_ends.setdefault((template[2][0][:2], template[2][-1][-1:]), []).append(template)
    return by_ends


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
    for i in reversed(range(len(literals) - 2)):
        if not literals[i + 1]:  # «{version}{note}»: the note is a phrase of its own, the version is what is before it
            values[i : i + 2] = _split_pair(values[i + 1])
    if not first and _HEADING.match(text):
        return None  # «{path}: not found» over «BLOCKING: …: not found»
    args: dict[str, object] = {}
    for name, value in zip(names, values, strict=True):
        if args.setdefault(name, value) != value:
            return None
        if name in _NAMES and any(mark in f"{value} " for mark in ("; ", " — ", ": ", "\n")):
            return None  # «{unit} restarted» over two phrases, the second of which ends so
        if "\n" in value and name not in _OUTPUTS:
            return None
    return args


def _split_pair(text: str) -> tuple[str, str]:
    """Two arguments with nothing between them: the second starts where a known phrase does."""
    for found in islice(_PAIR.finditer(text), _MAX_PAIRS):
        if recognise(text[found.start():].strip()) is not None:
            return text[: found.start()], text[found.start():]
    return text, ""


@lru_cache(maxsize=256)
def recognise(text: str) -> ServiceText | None:
    """The phrase *text* was made from, or None. *text*: one phrase, without outer spaces."""
    if not text or len(text) > _MAX_PHRASE_CHARS:
        return None
    templates = _templates()
    best: tuple[int, ServiceText] | None = None
    for ends in {(head, tail) for head in (text[:2], text[0], "") for tail in (text[-1], "")}:
        for letters, code, literals, names in templates.get(ends, ()):
            if best is not None and letters <= best[0]:
                break
            args = _match(literals, names, text)
            if args is not None:
                best = letters, ServiceText(text, code, args)
                break
    return best[1] if best is not None else None


# ── saying it ────────────────────────────────────────────────────────────────
def _translated() -> bool:
    """Whether the reader's language is not the helpers' own."""
    return resolve_locale() != "en"


@lru_cache(maxsize=1)
def _buttons() -> Mapping[str, str]:
    """The names of the bot's buttons: Russian → English, without the icon and what follows the name."""
    return {_ICON.sub("", _BUTTON_TAIL.sub("", text)): _ICON.sub("", _BUTTON_TAIL.sub("", en.STRINGS[key]))
            for key, text in reversed(ru.STRINGS.items()) if key.startswith(("btn_", "wizard_mode_")) and key in en.STRINGS}


def _in_english(text: str) -> str:
    """A helper's text for the English interface: «⬆️ Обновить агент» is «⬆️ Update the agent» there."""
    def named(match: re.Match[str]) -> str:
        parts = []
        for part in match.group(1).split(" → "):
            icon = found.group() if (found := _ICON.match(part)) else ""
            parts.append(icon + _buttons().get(part.removeprefix(icon), part.removeprefix(icon)))
        return f"«{' → '.join(parts)}»"
    return _MENTION.sub(named, text) if _CYRILLIC.search(text) else text


def _is_foreign(text: str) -> bool:
    """An English phrase, not a name, a number, a path — and not a text of the bot's own."""
    own = _BUTTON.sub("", text)
    if not _PROSE.search(own) or _CYRILLIC.search(own):
        return False
    return any(" " in part for part in own.strip().split(", "))  # «hysteria, nginx, subscription»: names


@lru_cache(maxsize=1)
def _kept() -> frozenset[str]:
    """The terms that stay English in the Russian interface (i18n/keep_english.txt), lower-cased."""
    lines = Path(service_en.__file__).with_name("keep_english.txt").read_text(encoding="utf-8").splitlines()
    return frozenset(line.lower() for line in lines if line and " " not in line and not line.startswith("#"))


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


def packages_unfinished(*answers: object) -> bool:
    """Whether one of *answers* — what a helper said — is about packages dpkg left half-done or whose
    dependencies do not fit: the text says «🩹 Доделать», so the message has to have that button (pkg:fix:…)."""
    return any(re.search(f"{_UNFINISHED}|{_CONFLICT}", str(answer), re.IGNORECASE) for answer in answers if answer)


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
    if _UTC_TIME.fullmatch(text):
        return when(text)  # a helper's «…T01:05:00Z» in the zone people see (utils/display_time.py)
    key = _STATE_ARGS.get(name, "") + text
    if name in _STATE_ARGS and (state := t(key)) != key:
        return state
    if (group := _LIST_ARGS.get(name)) is not None:
        codes = text.split(", ")
        named = [t(f"say_{group}_{code}") for code in codes]
        if any(name != f"say_{group}_{code}" for name, code in zip(named, codes, strict=True)):
            return ", ".join(name if name != f"say_{group}_{code}" else _word(code) or code
                             for name, code in zip(named, codes, strict=True))
    if name not in _VERBATIM and depth < _MAX_DEPTH and (known := _known(text, sources, depth + 1)) is not None:
        return known
    foreign = _is_english(text) if name in _OUTPUTS else _is_foreign(text)
    if sources is None or name in _VERBATIM or not foreign:
        return text
    sources.keep(text)
    return _spaced(text, _hint(text) or t("say_see_details"))


def _known_phrase(text: str, sources: _Sources | None, depth: int, separators: Sequence[str] = _SEPARATORS) -> str | None:
    """One phrase without a code, found by its text; None when the bot does not know it.

    The mark of a list («⛔ », «- », «🟢 ») stays in front. A text put together of phrases and
    names («hysteria: unchanged», «a: b; c») is known by its parts, cut at one of *separators*."""
    body = text.strip()
    if (mark := _MARK.match(body)) is not None and not _starts_with(recognise(body), mark[0].strip()):
        said = _known_phrase(body[mark.end():], sources, depth, separators)
        if said is not None:
            return _spaced(text, mark[0] + said)
    if (word := _word(body)) is not None:
        return _spaced(text, word)
    found = recognise(body)
    subject, colon, rest = body.partition(": ")
    inner = recognise(rest) if colon and " " not in subject else None
    if inner is not None and (found is None or found.msg == inner.msg):
        # «disk: 900 MiB free on /» fits «{size} free on /» too — with «disk: » in the size.
        found, subject = inner, f"{_subject(subject)}: "
    else:
        subject = ""
    said = _fill(found.msg, found.args, sources, depth) if found is not None else None
    if said is not None:
        return _spaced(text, subject + said)
    if (said := _known_pieces(body, sources, depth, separators)) is not None:
        return _spaced(text, said)
    marked = body if _is_foreign(body) else _BRACKETS.sub(lambda state: _word(state[0]) or state[0], body)
    return _spaced(text, marked) if marked != body else None


def _starts_with(found: ServiceText | None, mark: str) -> bool:
    """Whether the mark is the phrase's own («⚠ deployed …»)."""
    return found is not None and service_en.PHRASES[f"svc_{found.msg}"].strip().startswith(mark)


def _known_pieces(text: str, sources: _Sources | None, depth: int, separators: Sequence[str]) -> str | None:
    """*text* cut at the separator that leaves the least of it in English. A piece is cut
    further only at the separators after it, so the work stays small."""
    best: tuple[int, int] | None = None
    for at, separator in enumerate(separators):
        parts = text.split(separator)
        if not 1 < len(parts) <= (_MAX_LINES if separator == "\n" else _MAX_PARTS):
            continue
        rest = separators[at + 1:]
        # A comma is inside sentences too: there every other part must be a name.
        if separator == ", " and any(_is_foreign(part) and recognise(part.strip()) is None for part in parts):
            continue
        said = _known_parts(parts, separator, None, depth, rest)
        if said is not None and (best is None or _english_words(said) < best[0]):
            best = _english_words(said), at
        if separator == "\n" or (best is not None and not best[0]):
            break  # lines are lines; and nothing is left to say better
    if best is None:
        return None
    separator = separators[best[1]]
    return _known_parts(text.split(separator), separator, sources, depth, separators[best[1] + 1:])


def _word(text: str) -> str | None:
    """A state in one word where a name or a phrase could be («none», «(unset)», «all»)."""
    bare = text.strip("()<>[]")
    if not bare or len(bare) > 16 or (said := t(f"say_word_{bare.lower()}")) == f"say_word_{bare.lower()}":
        return None
    return text.replace(bare, said)


def _subject(name: str) -> str:
    """The name of a check («busy», «disk:boot») in the reader's language; any other name as it is."""
    key = f"say_check_{re.sub(r'[^a-z0-9]+', '_', name)}"
    return said if (said := t(key)) != key else name


def say_check(name: str) -> str:
    """The title of a finding: the check's name, and after it what it is about
    («disk:boot», «core:xray», «listen:0.0.0.0:443»)."""
    if not _translated():
        return name
    whole = _subject(name)
    check, colon, about = name.partition(":")
    if whole != name or not colon:
        return whole
    parts = about.split(":")
    said = [_subject(part) for part in parts]
    return f"{_subject(check)}: {' '.join(said) if said != parts else about}"


def _known(value: str, sources: _Sources | None, depth: int) -> str | None:
    """*value* in the reader's language, or None when the bot knows nothing in it."""
    if isinstance(value, ServiceText) and value.msg:
        said = _fill(value.msg, value.args, sources, depth)
        if said is not None:
            return _spaced(str.__str__(value), said)
    text = str.__str__(value)
    for at, separator in enumerate(_SEPARATORS[:2]):
        parts = text.split(separator)
        # Phrases joined into one text. A phrase that ends with an argument fits the whole of it
        # («already at or past {latest}»), so the parts go first when each is a phrase or a name.
        if 1 < len(parts) <= _MAX_LINES and any(recognise(part.strip()) for part in parts) and all(
                not _is_foreign(part) or _known_phrase(part, None, depth) is not None for part in parts):
            return _known_parts(parts, separator, sources, depth, _SEPARATORS[at + 1:])
    return _known_phrase(text, sources, depth)


def _known_parts(parts: Sequence[str], separator: str, sources: _Sources | None, depth: int,
                 separators: Sequence[str]) -> str | None:
    """Phrases joined into one text («a; b; c», lines): each by itself, when at least one is
    known. A phrase can have the separator inside, so the longest known run of parts goes first."""
    out: list[str] = []
    kept = _Sources() if sources is not None else None
    any_known = False
    at = 0
    while at < len(parts):
        said, end = _known_run(parts, at, separator, kept, depth, separators)
        if said is not None:
            any_known = True
            if end < 0:  # «… — a tail»: a phrase that brings its own separator («; the IP change follows»)
                out[-1] += said
            else:
                out.append(said)
            at = abs(end)
            continue
        part = _subject(parts[at]) if at == 0 and separator == ": " else parts[at]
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
    details = t("say_see_details")
    return separator.join(line for i, line in enumerate(out) if i == 0 or line != out[i - 1] or line != details)


def _known_run(parts: Sequence[str], at: int, separator: str, kept: _Sources | None, depth: int,
               separators: Sequence[str]) -> tuple[str | None, int]:
    """The phrase that starts at the part *at*, and the part after it — negative when the phrase
    has the separator in front of it as its own."""
    for end in range(min(len(parts), at + _MAX_JOINED), at, -1):
        joined = end - at > 1
        if end - at == len(parts):
            continue  # the caller has tried the text as one phrase
        if joined and all(recognise(part.strip()) is not None for part in parts[at:end]):
            continue  # «already at {version}» fits both of them, the second in the version
        text = separator.join(parts[at:end])
        if not text.strip():
            continue
        said = _known_phrase(text, kept, depth, () if joined else separators)
        if said is not None:
            return said, end
        tail = recognise(f"{separator.strip()} {text}") if at and separator.strip() else None
        if tail is not None and (said := _fill(tail.msg, tail.args, kept, depth)) is not None:
            return said, -end
    return None, at


def _english_words(text: str) -> int:
    return sum(word.lower() not in _kept() for word in _WORD.findall(_BUTTON.sub("", text)))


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


def shown_length(text: str) -> int:
    """The length of a message without the source texts it carries: they get the room that is left."""
    return len(_CARRIED.sub("", text))


def say(value: object, *, general: str = "") -> str:
    """*value* — what a helper said — for a message in the reader's language.

    Plain text without secrets: the caller escapes it, as it did the English one. *general*: what to say
    when the bot does not know the phrase and no hint fits (a context can be more exact than
    the common «сервер ответил ошибкой»)."""
    text = value if isinstance(value, str) else "" if value is None else str(value)
    if not _translated() or not text.strip():
        # In English a helper's text is shown as it is; the bot's own error is Russian in the log.
        own = isinstance(text, ServiceText) and text.msg.startswith(_OWN)
        return redact_text((own and _known(text, None, 0)) or _in_english(str.__str__(text)))
    sources = _Sources()
    said = _known(text, sources, 0)
    if said is None:
        plain = str.__str__(text)
        if not _is_english(plain):
            return redact_text(plain)
        said = _hint(plain) or general or t("say_unknown")
        sources = _Sources([plain])
    return with_source(redact_text(said), sources)


def say_short(value: object, limit: int) -> str:
    """:func:`say` for one line of a message: at most *limit* characters of what is shown at once.
    Cut after it is said: half a phrase without a code (a stored error) is not recognised."""
    body, mark, source = say(value).partition(DETAILS_OPEN)
    return body[:limit] + mark + source


def say_all(values: Iterable[object], separator: str = "; ") -> str:
    """Several answers in a row, each said by itself."""
    return separator.join(say(value) for value in values)


def say_sentence(value: object, *, general: str = "") -> str:
    """:func:`say` for a line of its own: with a capital letter."""
    said = say(value, general=general)
    return said[:1].upper() + said[1:]


def said_params(params: Mapping[str, object]) -> dict[str, object]:
    """The parameters of a service error (services/errors.py), ready for ``t(key, **params)``.
    ``source``: another program's words the error has explained already — only the details show them."""
    found: dict[str, object] = {}
    for name, value in params.items():
        if isinstance(value, str):
            value = with_source("", [value]) if name == "source" else say(value) if name in _SAID_PARAMS else value
        found[name] = value
    return found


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


def say_document(text: str, *, limit: int) -> str:
    """A text of many lines — a plan, a report — as a ``<pre>`` block, escaped and cut to
    *limit*: every known line in the reader's language, the rest (a diff, a command, a config)
    as it is; what other programs said inside a known line goes to the details."""
    sources = _Sources()
    said = str.__str__(text)
    if _translated():
        found = text if isinstance(text, ServiceText) and text.msg else recognise(said.strip())
        if found is not text and found is not None and "\n" not in service_en.PHRASES[f"svc_{found.msg}"]:
            found = None  # a phrase of one line over a text of many
        whole = _fill(found.msg, found.args, sources, 0) if isinstance(found, ServiceText) else None
        said = whole if whole is not None else _said_lines(said.split("\n"), sources, limit)
    else:
        said = _in_english(said)
    return _block(with_source(redact_text(said), sources), limit)


def _said_lines(lines: Sequence[str], sources: _Sources, limit: int) -> str:
    """Each line by itself, and no more of them than the message has room for."""
    out: list[str] = []
    size = 0
    for line in lines:
        out.append(_known_phrase(line, sources, 1) or line if line.strip() else line)
        size += len(out[-1]) + 1
        if size > limit:
            break
    return "\n".join(out)


def say_block(text: object, *, limit: int, general: str = "") -> str:
    """:func:`say` for a ``<pre>`` block, as :func:`say_document` makes it."""
    return _block(say(text, general=general), limit)


def _block(said: str, limit: int) -> str:
    body, mark, source = said.partition(DETAILS_OPEN)
    if len(body) > limit:
        body = f"{body[:limit]}\n…"
    return f"<pre>{escape(body, quote=False)}</pre>{escape(mark + source, quote=False)}"
