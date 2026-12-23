"""scripts/service_phrases.py: finds what the helpers say, and the table covers all of it.

docs/service-phrases.tsv is the audit of the English texts that reach the Russian bot from
outside the catalogues. The list comes from the sources, so a new phrase in a helper
cannot stay unnoticed: it has no row here, and the test names it.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("service_phrases", ROOT / "scripts/service_phrases.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up there
    spec.loader.exec_module(module)
    return module


sp = _load()


@pytest.fixture(scope="module")
def table() -> list[sp.Row]:  # type: ignore[name-defined]
    return sp.rows(ROOT)


def _templates(source: str, name: str = "") -> list[str]:
    return [p.template for p in sp.flat(sp.python_phrases(source, name))]


# ── the reader ───────────────────────────────────────────────────────────────
def test_an_f_string_becomes_a_template_with_named_arguments() -> None:
    assert _templates('raise Refused(f"{old[:12]} is not an ancestor of {latest} — see {data[\'log\']}")') == [
        "{old} is not an ancestor of {latest} — see {log}"]


def test_the_same_expression_is_one_argument_and_a_clash_gets_a_number() -> None:
    assert _templates('note(f"{a.name} and {a.name} not {b.name}")') == ["{name} and {name} not {name2}"]


def test_the_output_of_another_program_is_called_out() -> None:
    assert _templates('raise E(f"git fetch failed: {tail(r.stderr)}")') == ["git fetch failed: {out}"]


def test_the_phrases_inside_an_argument_are_found_too() -> None:
    assert _templates('note(f"the port is {\'held open\' if hold else \'released again\'}")') == [
        "the port is {hold}", "held open", "released again"]


def test_a_concatenation_is_one_phrase() -> None:
    assert _templates('note("the filter is off" + (f" ({why})" if why else "") + ", nothing changed")') == [
        "the filter is off{why}, nothing changed"]


def test_logs_commands_docstrings_and_keys_are_not_phrases() -> None:
    assert _templates('"""A docstring of the module."""\nlog.write("a line of the log")\nx = d["a_key"]\nrun("rm -rf it")') == []


def test_a_wizard_step_answers_through_stderr() -> None:
    source = 'print("no backup was taken", file=sys.stderr)\nprint("a line for the log")'
    assert _templates(source, "scripts/wizard/vpn-bot-wizard-cert") == ["no backup was taken"]
    assert _templates(source, "scripts/vpn-bot-cert") == []


def test_a_coded_phrase_keeps_its_code() -> None:
    (phrase,) = sp.python_phrases('raise Refused(phrase("port_taken", "port {port} is taken", port=p.number))')
    assert (phrase.code, phrase.template, [name for name, _, _ in phrase.args]) == ("port_taken", "port {port} is taken", ["port"])


def test_bash_failures_and_findings() -> None:
    source = '\n'.join((
        'die "origin/main does not resolve"', '# die "a comment is not one"', 'fail "$E_IFACE" "no default route"',
        'echo "Config not found: $CONFIG" >&2', 'echo "a line of the log"', 'row WARN sshd "sshd -T" "$F" "sshd not found"',
        'state="refuse"; reason="is a symlink"'))
    assert [text for _, text in sp.shell_phrases(source)] == [
        "origin/main does not resolve", "no default route", "Config not found: $CONFIG", "sshd not found", "is a symlink"]


# ── English words of a Russian string ────────────────────────────────────────
@pytest.mark.parametrize(("text", "words"), [
    pytest.param("Kill-switch: при обрыве трафик блокируется", ["Kill-switch"], id="a_word"),
    pytest.param("REALITY и Xray через relay, SNI {sni}", [], id="kept_terms"),
    pytest.param("Задайте XRAY_SNI в .env, см. docs/relay.md и /etc/vpn-bot/totp.key", [], id="names_and_paths"),
    pytest.param("Команда: <code>systemctl restart {unit}</code>", [], id="code_tag"),
    pytest.param("Срок сертификата Let's Encrypt — 90 дней", [], id="a_term_of_two_words"),
])
def test_english_words(text: str, words: list[str]) -> None:
    assert sp.english_words(text, sp.keep_english(ROOT)) == words


def test_keep_english_has_no_repeats() -> None:
    lines = [line.lower() for line in (ROOT / sp.KEEP_ENGLISH).read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    assert len(lines) == len(set(lines)), sorted({line for line in lines if lines.count(line) > 1})


# ── the table ────────────────────────────────────────────────────────────────
def test_every_phrase_has_a_russian_text(table: list[sp.Row]) -> None:  # type: ignore[name-defined]
    missing = [f"{row.source}: {row.now[:90]!r}" for row in table if not row.will_be]
    assert not missing, (
        "phrases without a Russian text: run `python scripts/service_phrases.py --write` and fill the last column of "
        + f"{sp.TABLE}:\n" + "\n".join(missing[:30]))


def test_a_code_means_one_phrase(table: list[sp.Row]) -> None:  # type: ignore[name-defined]
    meaning: dict[str, str] = {}
    for row in table:
        if row.code:
            assert meaning.setdefault(row.code, row.now) == row.now, row.code


def test_the_russian_text_has_the_same_arguments(table: list[sp.Row]) -> None:  # type: ignore[name-defined]
    wrong = [row.code for row in table
             if row.source.split(":")[0] in sp.PY_SOURCES and ":" not in row.code and row.will_be != sp.NOT_SHOWN
             and set(sp.PLACEHOLDER.findall(row.now)) != set(sp.PLACEHOLDER.findall(row.will_be))]
    assert not wrong


# ── the codes come from the sources, not from memory ─────────────────────────
def _source(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _codes(group: str) -> set[str]:
    return set(sp.CODES[group][2])


def test_state_and_step_codes_are_the_sources_own() -> None:
    agent, packages = _source("scripts/vpn-relay-agent"), _source("scripts/vpn-pkg-update")
    failover, netcheck, deploy = (
        _source("scripts/vpn-relay-failover"), _source("scripts/vpn-relay-netcheck"), _source("scripts/deploy.sh"))
    assert _codes("relay_update_state") == set(re.findall(r'\bnote\("([a-z]+)"', agent))

    steps = re.search(r"^DEPLOY_STEPS=\(([^)]*)\)", deploy, re.MULTILINE)
    reasons = re.search(r"^DEPLOY_FAIL_REASONS=\(([^)]*)\)", deploy, re.MULTILINE)
    assert steps is not None and reasons is not None
    assert _codes("deploy_step") == set(steps.group(1).split())
    # The last three are the readers' own verdicts: deploy.sh cannot print them any more.
    assert _codes("deploy_reason") == set(reasons.group(1).split()) | {"timeout", "oom_killed", "stalled"}
    assert set(re.findall(r'deploy_warn_marker ([a-z_]+) ', deploy)) <= _codes("deploy_warn")

    assert set(re.findall(r'progress\.step\("([a-z]+)"', packages)) | {"starting", "done"} == _codes("packages_step")
    failed = set(re.findall(r'"failed", reason="([a-z_]+)"', packages)) | set(re.findall(r'"reason": "([a-z_]+)"', packages))
    assert failed <= _codes("packages_fail")

    assert set(re.findall(r'"reason": "([a-z_]+)"', failover)) | set(re.findall(r'\breason="([a-z_]+)"', failover)) == _codes(
        "failover_reason")
    results = re.search(r"^RESULTS = \(([^)]*)\)", netcheck, re.MULTILINE)
    assert results is not None
    assert set(re.findall(r'"([a-z]+)"', results.group(1))) | {"unknown"} == _codes("net_result")
