"""What a helper, the relay agent, deploy.sh or another program said reaches the user through
one place only: services/service_text.py (docs/wizard.md, CONTRIBUTING.md).

The rules here read the bot's sources, not its screens, so they also hold for a message no
test renders:

* a field of an answer (``.message``, ``.error``, ``["why"]``, ``str(exc)``) is never escaped
  into a message or given to ``t(...)`` as it is — ``say``, ``say_code``, ``service_error_text``
  and the like go in between;
* a service error names a catalogue string (``key=``): its own text is for the log;
* i18n/ru.py has no English word outside i18n/keep_english.txt;
* no Russian text is written into the code: it would be shown in the English interface.
"""

from __future__ import annotations

import ast
import importlib
import re
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import pytest

from i18n import en, ru
from scripts.service_phrases import english_words, keep_english, keyless_errors

ROOT = Path(__file__).resolve().parents[1]

ANSWER_FIELDS = frozenset({"message", "text", "error", "why", "reason", "detail", "last_error", "stderr", "stdout",
                           "output", "excerpt"})
LOCALS = frozenset({"exc", "err", "error", "why", "reason", "detail"})
# Say it in the reader's language (or give the text to the technical details).
SAYING = frozenset({"say", "say_all", "say_code", "say_short", "say_sentence", "say_document", "say_block", "say_check", "said_error",
                    "error_said", "said_params", "with_source", "service_error_text", "reason_said", "refusal_text",
                    "_reasons_said"})
NOT_SHOWN = frozenset({"len", "bool", "isinstance", "any", "all"})
# (file, what is substituted): why it is not an answer.
ALLOWED = {
    ("bot/deploy_views.py", "warning.text"): "the branch of the English interface",
    ("bot/dns_views.py", "dep.detail"): "the names of units and relays",
    ("bot/relays.py", "reason"): "a phrase of the bot's own (probe_reason_text), given by the caller",
    ("bot/site_views.py", "status.hy2.get('detail')"): "a path or an address",
    ("services/relay_health.py", "reason"): "a phrase of the bot's own (probe_reason_text)",
    ("services/template_text.py", "run.text"): "the admin's own description of a template",
    ("warp/split_manager.py", "reason"): "a phrase of the bot's own (warp_split_guard_*)",
}


def called(node: ast.Call) -> str:
    return ast.unparse(node.func).rsplit(".", 1)[-1]


def raw_answers(node: ast.AST, translated: frozenset[str]) -> Iterator[str]:
    """The fields of an answer inside *node* that no saying call stands around."""
    if isinstance(node, ast.Compare | ast.Lambda):
        return
    if isinstance(node, ast.Call):
        name = called(node)
        if name in SAYING or name in NOT_SHOWN:
            return
        if name == "t":  # its key is no text of an answer; its values are looked at by themselves
            return
        if name == "get" and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in ANSWER_FIELDS:
            yield ast.unparse(node)
            return
        inside = [*node.args, *(k.value for k in node.keywords), *([] if isinstance(node.func, ast.Name) else [node.func])]
        for part in inside:
            yield from raw_answers(part, translated)
        return
    if isinstance(node, ast.IfExp):
        yield from raw_answers(node.body, translated)
        yield from raw_answers(node.orelse, translated)
        return
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value in ANSWER_FIELDS:
        yield ast.unparse(node)
        return
    if isinstance(node, ast.Attribute):
        if node.attr in ANSWER_FIELDS:
            yield ast.unparse(node)
        elif not isinstance(node.value, ast.Name):  # exc.count is a number of the bot's own
            yield from raw_answers(node.value, translated)
        return
    if isinstance(node, ast.Name):
        if node.id in LOCALS and node.id not in translated:
            yield node.id
        return
    for child in ast.iter_child_nodes(node):
        yield from raw_answers(child, translated)


def said_names(function: ast.AST) -> frozenset[str]:
    """The local names every assignment of which is said already: ``error = service_error_text(exc)``."""
    assigned: dict[str, bool] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            clean = next(raw_answers(node.value, frozenset()), None) is None
        elif isinstance(node, ast.For | ast.comprehension):
            targets, clean = [node.target], next(raw_answers(node.iter, frozenset()), None) is None
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                assigned[target.id] = assigned.get(target.id, True) and clean
    return frozenset(name for name, clean in assigned.items() if clean)


def raw_substitutions(tree: ast.Module) -> Iterator[tuple[int, str]]:
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    for function in functions:
        translated = said_names(function)
        for call in ast.walk(function):
            if not isinstance(call, ast.Call):
                continue
            name = called(call)
            shown = [k.value for k in call.keywords] if name == "t" else call.args if name in {"h", "code", "pre", "escape"} else []
            for value in shown:
                yield from ((call.lineno, what) for what in raw_answers(value, translated))


def error_keys(tree: ast.Module) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
            for keyword in node.exc.keywords:
                if keyword.arg == "key" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
                    yield keyword.value.value


def cut_before_said(tree: ast.Module) -> Iterator[int]:
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and called(call) in {"say", "say_short", "say_sentence", "say_block"} and call.args:
            if isinstance(call.args[0], ast.Subscript) and isinstance(call.args[0].slice, ast.Slice):
                yield call.lineno


class Scan(NamedTuple):
    raw: list[tuple[int, str]]
    keys: list[str]
    cut: list[int]
    russian: list[tuple[int, str]]


@lru_cache(maxsize=1)
def scan() -> dict[str, Scan]:
    """What the rules find in every source. One tree at a time: all of them are 130 MB, and the whole
    suite shares one process with production next to it (CLAUDE.md)."""
    found = {}
    for path in (p for folder in ("bot", "services", "warp") for p in sorted((ROOT / folder).rglob("*.py"))):
        name = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found[name] = Scan(list(raw_substitutions(tree)), list(error_keys(tree)), list(cut_before_said(tree)),
                           list(russian_literals(tree)))
    return found


def test_an_answer_is_never_put_into_a_message_as_it_is() -> None:
    found = {(name, what): line for name, scanned in scan().items() for line, what in scanned.raw}
    extra = [f"{name}:{line}: {what}" for (name, what), line in sorted(found.items()) if (name, what) not in ALLOWED]
    assert not extra, (
        "said in English in every interface — put services/service_text.py in between: say() for a text, "
        "say_code() for a state or a step, service_error_text() for an exception"
    )
    assert not set(ALLOWED) - set(found), "gone from the code — take it out of ALLOWED"


@pytest.mark.parametrize(("source", "found"), [
    pytest.param("t('x', error=h(reply.error))", ["reply.error"], id="field"),
    pytest.param("h(str(exc))", ["exc"], id="exception"),
    pytest.param("t('x', why=h((run['message'] or '')[:200]))", ["run['message']"], id="slice_of_an_item"),
    pytest.param("h(f'{unit}: {row.get(\"why\")}')", ["row.get('why')"], id="f_string"),
    pytest.param("t('x', error=h(say(reply.error)))", [], id="said"),
    pytest.param("t('x', error=h(service_error_text(exc)))", [], id="service_error"),
    pytest.param("t('x', count=exc.count)", [], id="number"),
])
def test_the_rule_sees_a_raw_answer(source: str, found: list[str]) -> None:
    tree = ast.parse(f"def f():\n    return {source}\n")
    assert sorted({what for _, what in raw_substitutions(tree)}) == found


def test_a_name_that_holds_a_said_text_is_fine() -> None:
    tree = ast.parse("def f(push):\n    error = service_error_text(push.error)\n    return h(error)\n")
    assert not list(raw_substitutions(tree))


def test_every_service_error_names_its_string() -> None:
    assert not keyless_errors(ROOT), "raise it with key= and add the string to i18n/ru.py and i18n/en.py"
    known = {key for key in ru.STRINGS if key in en.STRINGS}
    used = {key for scanned in scan().values() for key in scanned.keys}
    assert len(used) > 100
    assert not sorted(used - known)


def test_the_russian_catalogue_has_no_english_word() -> None:
    keep = keep_english(ROOT)
    left = {key: words for key, text in ru.STRINGS.items() if (words := english_words(text, keep))}
    assert not left, "translate the word, put a command or a value into <code>, or add the term to i18n/keep_english.txt"


# The words of the two screens «🛡 Отказоустойчивость» took the place of: nobody has to know them.
_GONE = re.compile(r"(?i)hub|fallback|failover|legacy|фолб[эе]к|фейловер|легаси|\bхаб")
# What is written so on the server: a path, a command. And GitHub.
_NAMES = re.compile(r"\{\w+\}|/etc/vpn-bot/dns_failover|vpn-relay-failover|GitHub|github")


@pytest.mark.parametrize("catalogue", ["ru", "en", "service_ru", "service_en"])
def test_no_text_says_hub_fallback_failover_or_legacy(catalogue: str) -> None:
    strings = importlib.import_module(f"i18n.{catalogue}").STRINGS
    assert not {key: text for key, text in strings.items() if _GONE.search(_NAMES.sub("", text))}


# ── the other way round: no Russian in the English interface ──
_RUSSIAN = re.compile(r"[А-Яа-яЁё]{2,}")
_QUOTED = re.compile(r"«[^»]*»?|[^«]*»")  # the name of a button, or a part of it in an f-string
_FOR_THE_LOG = re.compile(r"(^|\.)(logger|logging)\.|(Error|Mismatch|Operation|NotFound|Denied|Blocked|Refused|Exception)$"
                          r"|^super\(\)\.__init__$|^re\.\w+$")
RUSSIAN_IN_CODE = {
    "bot/param_input.py": "what an admin types: the units and «off»",
    "services/dns.py": "what an admin types as a TTL",
    "services/key_expiry.py": "the Russian plural forms: _days_noun_for picks the language",
    "services/traffic_stats.py": "the reasons as the database holds them: reason_said translates",
}


def russian_literals(tree: ast.Module) -> Iterator[tuple[int, str]]:
    skipped: set[int] = set()
    for node in ast.walk(tree):
        comment = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)  # a docstring too
        log = isinstance(node, ast.Call) and _FOR_THE_LOG.search(ast.unparse(node.func))
        if comment or log or isinstance(node, ast.Raise | ast.Assert):
            skipped |= {id(child) for child in ast.walk(node)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped:
            if _RUSSIAN.search(_QUOTED.sub("", node.value)):
                yield node.lineno, node.value[:80]


def test_no_russian_text_is_written_into_the_code() -> None:
    found = {name: [f"{line}: {text}" for line, text in scanned.russian] for name, scanned in scan().items()}
    extra = {name: lines for name, lines in found.items() if lines and name not in RUSSIAN_IN_CODE}
    assert not extra, "an English reader sees it as it is — move it to i18n/ru.py and i18n/en.py"
    assert not [name for name in RUSSIAN_IN_CODE if not found.get(name)], "gone — take it out of RUSSIAN_IN_CODE"


def test_a_text_is_said_before_it_is_cut() -> None:
    """Half a phrase without a code is not recognised: say_short cuts what was said."""
    assert not [f"{name}:{line}" for name, scanned in scan().items() for line in scanned.cut]
