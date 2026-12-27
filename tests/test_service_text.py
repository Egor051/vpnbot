"""What a helper said, in the reader's language (services/service_text.py).

A code first, then the text (a relay whose agent is older than the codes), then a general
phrase — with the source text in the details, never dropped. The input is another host's:
junk, depth and length must neither raise nor get through as they are.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from i18n import use_locale
from services.service_text import (
    DETAILS_CLOSE,
    DETAILS_OPEN,
    DETAILS_SPLIT,
    ServiceText,
    recognise,
    said_params,
    say,
    say_all,
    say_code,
    say_document,
    say_short,
    service_text,
    service_texts,
)

DETAILS = f"{DETAILS_OPEN}Технические подробности{DETAILS_SPLIT}"


@pytest.fixture(autouse=True)
def russian() -> Iterator[None]:
    with use_locale("ru"):
        yield


def marked(text: str) -> str:
    return f"{DETAILS}{text}{DETAILS_CLOSE}"


# ── reading an answer ──
def test_a_text_keeps_its_code_through_str_and_a_slice() -> None:
    said = service_text({"message": "already at or past v3.6.0", "msg": "already_at_past", "args": {"latest": "v3.6.0"}}, "message")
    assert said == "already at or past v3.6.0"  # the log and the audit see the English text
    for same in (said[:300], str(said), str(RuntimeError(said))):
        assert isinstance(same, ServiceText) and same.msg == "already_at_past", type(same)
    assert not isinstance(f"{said}", ServiceText) or f"{said}" == said


def test_other_keys_and_lists_have_their_codes_next_to_them() -> None:
    record = {
        "error": "refused: x", "error_msg": "refused_x", "error_args": {"x": 1},
        "warnings": ["a", "b"], "warnings_msgs": [{"msg": "one", "args": {"n": 2}}, None],
    }
    error = service_text(record, "error")
    assert (error.msg, dict(error.args)) == ("refused_x", {"x": "1"})
    first, second = service_texts(record, "warnings")
    assert (first.msg, first.args, second.msg) == ("one", {"n": "2"}, "")


@pytest.mark.parametrize("record", [
    pytest.param({"text": "x", "msg": 5}, id="msg_not_text"),
    pytest.param({"text": "x", "msg": "Bad Code"}, id="msg_not_a_code"),
    pytest.param({"text": "x", "msg": "../etc"}, id="msg_a_path"),
    pytest.param({"text": "x"}, id="none"),
])
def test_a_junk_code_is_dropped(record: dict[str, object]) -> None:
    assert service_text(record).msg == ""


def test_junk_arguments_are_dropped_and_long_ones_cut() -> None:
    args = {"ok": "v" * 9000, "Bad": "x", "list": [1], "flag": True, **{f"a{i}": "x" for i in range(100)}}
    said = service_text({"text": "x", "msg": "code", "args": args})
    assert len(str(said.args["ok"])) == 2000
    assert not {"Bad", "list", "flag"} & said.args.keys()
    assert len(said.args) <= 24
    assert service_text({"text": None, "msg": "code"}) == ""
    assert service_texts({"w": "not a list"}, "w") == []


def test_a_phrase_nested_too_deep_becomes_its_text() -> None:
    value: object = "end"
    for _ in range(50):
        value = {"text": "t", "msg": "code", "args": {"x": value}}
    service_text({"text": "x", "msg": "code", "args": {"x": value}})  # no recursion error


# ── the examples of the task ──
@pytest.mark.parametrize(("english", "russian_text"), [
    pytest.param("already at or past v3.6.0", "уже стоит последняя версия (v3.6.0)", id="noop"),
    # Written into the database by a bot that still named the command: it is in the details now.
    pytest.param("the upgrade's unit ended without a verdict — journalctl -u vpn-pkg-update on the relay",
                 "итог она записать не успела — подробности ниже" + marked("journalctl -u vpn-pkg-update on the relay"), id="unit"),
])
def test_a_text_without_a_code_is_recognised(english: str, russian_text: str) -> None:
    assert say(english) == russian_text


@pytest.mark.parametrize(("english", "part"), [
    pytest.param("vpn.example.com: acme.sh still calls the old hook (/etc/x.sh) — adopt it («Принять текущий "
                 "сертификат»): then every reader of the registry gets the renewal", "/etc/x.sh", id="hook"),
    pytest.param("acme.sh renews with another Cloudflare token (…abcd, the bot's is …ef01) — «Проверить "
                 "продление» switches it to the bot's", "…abcd", id="token"),
])
def test_the_certificate_notes_are_recognised(english: str, part: str) -> None:
    said = say(english)
    assert said != english and part in said and DETAILS_OPEN not in said


def test_several_phrases_in_one_text_are_said_each() -> None:
    said = say("already at or past v3.6.0; already at or past v3.7.0")
    assert said == "уже стоит последняя версия (v3.6.0); уже стоит последняя версия (v3.7.0)"
    assert say_all(["already at or past v1", "готово"]) == "уже стоит последняя версия (v1); готово"


# ── what the bot does not know ──
def test_a_line_is_cut_after_it_is_said() -> None:
    stored = "the upgrade's unit ended without a verdict"
    assert say_short(stored, 12) == say(stored)[:12]
    unknown = "a trouble nobody has translated " * 9
    assert say_short(unknown, 10) == say(unknown)[:10] + marked(unknown.strip())
    with use_locale("en"):
        assert say_short(unknown, 10) == unknown[:10]


def test_an_unknown_phrase_is_general_with_its_text_in_the_details() -> None:
    english = "some brand new phrase of a newer helper"
    assert say(english) == "сервер ответил ошибкой. Её текст — в технических подробностях" + marked(english)
    assert say(english, general="агент не обновился") == "агент не обновился" + marked(english)
    assert say("oops").endswith(marked("oops"))  # one word is enough for an answer as a whole


def test_an_unknown_code_falls_back_to_the_text() -> None:
    assert say(ServiceText("already at or past v3.6.0", "code_of_tomorrow")) == "уже стоит последняя версия (v3.6.0)"


def test_the_output_of_another_program_gets_a_cause_and_goes_to_the_details() -> None:
    output = "E: You don't have enough free space: No space left on device"
    said = say(f"apt-get exited 100: {output}")
    assert "на диске нет места" in said.lower() and "free space" not in said.partition(DETAILS_OPEN)[0]
    assert said.endswith(marked(output))


@pytest.mark.parametrize(("output", "cause"), [
    pytest.param("E: Could not get lock /var/lib/dpkg/lock-frontend", "менеджер пакетов занят", id="apt_lock"),
    pytest.param("fatal: unable to access: Could not resolve host: github.com", "на сервере не находятся имена", id="dns"),
    pytest.param("nginx: [emerg] unknown directive \"foo\"", "nginx не принял конфиг", id="nginx"),
    pytest.param("Job for x.service failed because the control process exited with error code.", "служба не запустилась", id="systemd"),
    pytest.param("9109: Invalid access token", "Cloudflare не принял токен", id="cloudflare"),
    pytest.param("TimeoutExpired", "ответа не дождались", id="python_error"),
    pytest.param("[Errno 2] No such file or directory: '/usr/local/sbin/x'", "нужного файла", id="no_file"),
])
def test_a_usual_error_has_a_cause(output: str, cause: str) -> None:
    said, _, source = say(output).partition(DETAILS_OPEN)
    assert cause in said and output.removeprefix("nginx: ") in source


def test_a_secret_does_not_get_into_the_details() -> None:
    said = say("curl failed badly with Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123456789")
    assert "abcdefghijklmnopqrstuvwxyz0123456789" not in said


@pytest.mark.parametrize("text", [
    pytest.param("", id="empty"), pytest.param("  ", id="blank"), pytest.param("v3.6.0", id="version"),
    pytest.param("Xray, nginx", id="terms"), pytest.param("Привет, это уже русский", id="russian"),
    pytest.param("vpn-relay-agent.service", id="unit"), pytest.param("203.0.113.5:443", id="address"),
])
def test_a_name_or_a_russian_text_is_left_alone(text: str) -> None:
    assert say(text) == text


def test_the_english_interface_shows_the_helpers_text() -> None:
    with use_locale("en"):
        for text in ("already at or past v3.6.0", "some brand new phrase", "nginx: [emerg] x"):
            assert say(text) == text
        assert say_document("a <plan>\nalready at or past v1", limit=2500) == "<pre>a &lt;plan&gt;\nalready at or past v1</pre>"
        assert say_code("packages_step", "code_of_tomorrow") == "code_of_tomorrow"


# ── states, steps, documents, errors ──
def test_a_state_or_a_step_is_named() -> None:
    assert say_code("packages_step", "upgrade") == "установка пакетов"
    assert say_code("packages_fail", "disk:boot") == "мало места в /boot"
    assert say_code("relay_update", "noop") == "✅ обновлять нечего"
    assert say_code("packages_step", "code_of_tomorrow") == "неизвестно" + marked("code_of_tomorrow")
    assert say_code("packages_step", None) == "неизвестно"


def test_a_document_is_said_line_by_line() -> None:
    text = "- old line of a diff\n  already at or past v3.6.0\n+ new line of a diff"
    assert say_document(text, limit=2500) == (
        "<pre>- old line of a diff\n  уже стоит последняя версия (v3.6.0)\n+ new line of a diff</pre>")


def test_only_what_was_said_is_translated_in_the_parameters_of_an_error() -> None:
    params = said_params({"error": "already at or past v1", "name": "my old phone", "count": 3})
    assert params == {"error": "уже стоит последняя версия (v1)", "name": "my old phone", "count": 3}


# ── cost ──
def test_a_hostile_text_is_cheap() -> None:
    started = time.monotonic()
    for text in ("a; " * 20000, "refused: " * 400, "\n" * 5000, "(" * 3000 + ")" * 3000, "relay  has " * 300):
        say(text)
        say_document(text, limit=2500)
    assert time.monotonic() - started < 10  # ~0.3 s on a usual host


def test_the_cache_of_recognised_texts_is_bounded() -> None:
    assert recognise.cache_info().maxsize == 256
    assert recognise("x" * 5000) is None
