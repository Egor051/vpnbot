"""The bot never sends its owner to a console (CONTRIBUTING.md «No Console»).

A text of the four catalogues that asks a person to do something on a server — run a command, edit
.env, restart the bot, read a journal — fails here: such a step is a button, or the bot does it by
itself. What cannot be one is listed in i18n/console_allowed.txt with the reason. The list has no
place for «a later pull request will do it»: that debt is paid, and a text starts with its button.

A command named in a text is not always an instruction: «проверит sshd -t» says what the bot does,
«apt-get upgrade failed» what happened. So a command counts unless its sentence tells of a doer or
of an outcome — and always counts next to an imperative. Everything else is an imperative and what
it is about in one clause.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

from i18n import en, ru, service_en, service_ru

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = ROOT / "i18n/console_allowed.txt"
CATALOGUES = {"ru": (ru.STRINGS, service_ru.STRINGS), "en": (en.STRINGS, service_en.STRINGS)}
FOREVER = "[постоянные]"
LATER = re.compile(r"(?i)\bPR-?\d|\bпока\b|\bпотом\b|\bвременн|\bпозже\b|\bдолг\b|\bTODO\b")  # not a reason: a promise

_TAG = re.compile(r"</?[a-z][^>]*>")
_BUTTON = re.compile(r"«(?:[^«»]|«[^«»]*»)*»")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[^a-zа-яё])|\n+")
_COMMAND = re.compile(
    r"(?<![\w/.-])(?:"
    r"sudo\s+(?:-|[A-Z]+=|[a-z]+[-_./]|(?:bash|sh|systemctl|apt|dpkg|ufw|rm|cat|nano)\b)"
    r"|systemctl\s+(?:-|start|stop|restart|reload|status|enable|disable|unmask|mask|reset-failed|daemon-reload|cat|edit|show)\b"
    r"|systemctl\s+--\w|journalctl\b|dpkg\s+-|dkms\s+(?:status|autoinstall|install|build)\b|modprobe\s+[a-z]|sshd\s+-[tT]\b"
    r"|apt(?:-get|-mark)?\s+(?:-|(?:install|update|upgrade|full-upgrade|dist-upgrade|remove|purge|autoremove|unhold)\b)"
    r"|netplan\s+(?:apply|generate|try|set)\b|ufw\s+(?:allow|enable|disable|delete|status|reload)\b"
    r"|(?:bash|sh|python3?)\s+[\w./-]*[./]\w|ssh\s+\w+@"
    r"|(?:chmod|chown|mkdir|mv|rm|cp|nano)\s+(?:-\w|/|\d))")


class Language(NamedTuple):
    verb: re.Pattern[str]  # an imperative: next to a command it is an instruction
    told: re.Pattern[str]  # who does it, or how it ended: then the command is a description
    forms: tuple[re.Pattern[str], ...]


def _forms(*patterns: str) -> tuple[re.Pattern[str], ...]:
    # «~»: anything within the clause.
    return tuple(re.compile(pattern.replace("~", r"[^,;:!?—()\n]*?"), re.IGNORECASE) for pattern in patterns)


_RU_DO = (r"\b(?:выполни|запусти|перезапусти|перезагрузи|проверь|измени|исправь|поправь|задай|укажи|пропиши|впиши|убери|удали|"
          r"установи|поставь|создай|сбрось|смени|поменяй|замени|приведи|настрой|сними|добавь|включи|выключи|отключи|посмотри|"
          r"останови|сделай|верни|скопируй|собери|открой|обнови|перенеси|почини|подними)(?:те)?\b")
_RU_EDIT = (r"\b(?:измени|исправь|поправь|задай|укажи|пропиши|впиши|убери|удали|смени|поменяй|замени|добавь|верни|подними|"
            r"почини)(?:те)?\b")
_EN_START = r"(?:^|[.:;,(!?—–•>`]\s*|\b(?:then|first|and|or|either|please|you)\s+)"
_EN_DO = (_EN_START + r"(?:run|restart|reboot|check|fix|edit|set|change|delete|remove|install|create|reset|restore|add|see|look|"
          r"start|stop|update|deploy|correct|move|do|copy|build|rotate)\b(?!=)")
_EN_EDIT = _EN_START + r"(?:fix|edit|set|change|delete|remove|add|correct|rotate|raise|restore)\b"
# A setting, a file or a place of the server.
_FILES = (r"(?:\.env\b|\b\w[\w-]*\.(?:conf|json|ya?ml|service|list)\b|\bnetplan\b|(?-i:\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b)|"
          r"/(?:etc|var|root|opt|usr)/|\binstall-cert\b)")

LANGUAGES = {
    "ru": Language(
        verb=re.compile(_RU_DO, re.IGNORECASE),
        told=re.compile(r"(?i)\b(?:проверит|перенес[её]т|сверит|удалит|поставит|проверяю|проверка|донастройка|"
                        r"завершил\w*|не выполнил\w*|не удал\w*|не смог\w*|ошибк\w*)\b"),
        forms=_forms(
            _RU_DO + r"~\bна (?:(?:этом|самом|главном|новом|основном) )?(?:сервере|relay|хосте)\b",
            r"\bна (?:(?:этом|самом|главном|новом|основном) )?(?:сервере|relay|хосте)(?: \{\w+\}| \([^)]*\))?:? " + _RU_DO,
            _RU_DO + r"~(?<!ные )(?<!ных )(?<!ый )\b(?:вручную|руками|от root|из консоли|в консоли|в терминале)\b",
            r"\b(?:перезапусти|перезагрузи)(?:те)?\b",
            _RU_EDIT + r"~(?:\bконфиг(?!урац)|\bнастройки (?:Xray|Hysteria2|AWG|WARP|nginx|SSH)\b|" + _FILES + ")",
            r"\bпроверь(?:те)?\b(?:~|, что ~)(?:\bслужб|\bконфиг|\bжурнал|\bсеть\b|\bфайрвол|\bвладельца\b|\bзапущен|\w@\w|"
            + _FILES + ")",
            r"\b(?:нужна|требуется|потребуется)\b~\bручная проверка\b|\bручной откат\b",
            r"\b(?:настрой|почини)(?:те)?\b~\bсеть\b",
            r"\bприведи(?:те)?\b~\bв (?:соответствие|порядок)\b",
            r"\bосвободи(?:те)?\b~\bместо\b",
            r"\b(?:подключи|зайди|войди)(?:тесь|сь|те)?\b~(?:\bSSH\b|\bна сервер\b|\bна relay\b|\bновым соединением\b)",
            r"\bbot\.log\b|\blast\.json\b|/var/log/\S+\.log\b|/root/\S+\.log\b|\bлог на (?:самом )?(?:сервере|relay)\b",
            r"\b(?:причина|подробности)\b~(?:— )?\bв (?:её |его )?журнале\b|\bв логе\b(?![^.\n]*«»)",
        ),
    ),
    "en": Language(
        verb=re.compile(_EN_DO, re.IGNORECASE),
        told=re.compile(r"(?i)\b(?:failed|fails|exit|reached|said|did not answer|would|removed by|checks|keeps?|not installed after|"
                        r"after the run|owned by|checking|simulated|broken run|answered|shows|cannot tell)\b"),
        forms=_forms(
            _EN_DO + r"~\bon (?:the |this |that )?(?:(?:new|main) )?(?:server|relay|host)\b(?! \{|'s)",
            r"\bon (?:the|that|this) (?:new |main )?(?:server|relay|host)(?: \([^)]*\))?:? " + _EN_DO.removeprefix(_EN_START),
            _EN_DO + r"~(?<!imported )(?<!up )(?<!added )\b(?:by hand|manually|as root|from the console)\b",
            _EN_START + r"(?:restart|reboot) (?:the (?:bot|proxy|service|server|relay)\b|vpn-bot)",
            _EN_EDIT + "~" + _FILES,
            _EN_START + r"check\b(?!=)~(?:\bthe services?\b|\bconfigs?\b|\bruntime\b|\bjournal\b|\bnetwork\b|\bfirewall\b|\bthe owner\b|\w@\w|"
            + _FILES + ")",
            r"\bmanual (?:rollback|vpn check|server-side verification)\b",
            _EN_START + r"(?:fix|set up)\b~\bnetwork\b",
            _EN_START + r"set\b~\bright\b",
            _EN_START + r"free (?:up|some)\b",
            _EN_START + r"(?:connect|log in)\b~(?:\bSSH\b|\bto the server\b|\binto the relay\b|\bnew (?:connection|session)\b)",
            r"\bbot\.log\b|\blast\.json\b|/var/log/\S+\.log\b|/root/\S+\.log\b|\blog on the (?:server|relay)\b",
            r"\bjournal has the cause\b|\bthe bot's log\b|\bcheck logs\b|\b(?:is|are) in the log\b(?![^.\n]*«»)",
        ),
    ),
}


def asks(text: str, language: str) -> str:
    """The words of *text* that send its reader to a server's console; "" — none."""
    rules = LANGUAGES[language]
    # A button is the way out of a console, and its name is not an instruction of the text.
    for sentence in _SENTENCE.split(_BUTTON.sub("«»", _TAG.sub("", text))):
        command = _COMMAND.search(sentence)
        if command is not None and (rules.verb.search(sentence) or not rules.told.search(sentence)):
            return command[0]
        if sentence.rstrip().endswith("?"):
            continue  # the bot asks what it should do
        for form in rules.forms:
            if (found := form.search(sentence)) is not None:
                return found[0].strip()
    return ""


def asking() -> dict[str, dict[str, str]]:
    """key → language → the words that ask."""
    found: dict[str, dict[str, str]] = {}
    for language, catalogues in CATALOGUES.items():
        for strings in catalogues:
            for key, text in strings.items():
                if words := asks(text, language):
                    found.setdefault(key, {})[language] = words
    return found


def listed(source: str) -> Iterator[tuple[str, str, str]]:
    """(section, key, reason) of every entry of the exceptions' list, in its order."""
    section = ""
    for line in source.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith("["):
            section = line.strip()
            continue
        key, _, reason = line.partition("|")
        yield section, key.strip(), reason.strip()


@pytest.fixture(scope="module")
def entries() -> list[tuple[str, str, str]]:
    return list(listed(ALLOWED.read_text(encoding="utf-8")))


def test_no_text_sends_its_reader_to_the_console(entries: list[tuple[str, str, str]]) -> None:
    allowed = {key for _section, key, _reason in entries}
    new = [f"{key}: {words}" for key, words in asking().items() if key not in allowed]
    assert not new, ("a text asks to do something on a server — say which button does it, or that the bot does; "
                     f"if neither can be, add the key and the reason to {ALLOWED.relative_to(ROOT)}:\n" + "\n".join(new))


def test_the_list_has_nothing_to_spare(entries: list[tuple[str, str, str]]) -> None:
    found = asking()
    spare = [key for _section, key, _reason in entries if key not in found]
    assert not spare, f"the key is gone or its text no longer sends to the console — delete the line: {spare}"
    keys = [key for _section, key, _reason in entries]
    assert sorted(set(keys)) == sorted(keys), "a key is listed twice"


def test_every_entry_is_permanent_and_has_a_reason(entries: list[tuple[str, str, str]]) -> None:
    sections = [line.strip() for line in ALLOWED.read_text(encoding="utf-8").splitlines() if line.startswith("[")]
    assert sections == [FOREVER], "only what stays in the console for good is listed: a text gets its button in the same pull request"
    assert {section for section, _key, _reason in entries} == {FOREVER}
    assert not [key for _section, key, reason in entries if not reason]
    assert not [f"{key} | {reason}" for _section, key, reason in entries if LATER.search(reason)]


@pytest.mark.parametrize("text", [
    "Включите его: sudo systemctl enable --now warp-routes",
    "Служба не запустилась. systemctl status vpn-bot",
    "Итог неизвестен, см. journalctl -u vpn-bot-deploy",
    "Сначала выполните dpkg --configure -a",
    "Не найден ssh: apt install openssh-client",
    "Загрузите модуль: modprobe amneziawg",
    "Поменяйте адрес и выполните netplan apply",
    "Обновите relay: bash /opt/vpn-service/scripts/redeploy.sh",
    "<b>Агент</b>: <code>sudo vpn-bot-totp-reset 1</code>",
    "Выполните на сервере {command}",
    "На этом relay (root) выполните одну строку",
    "Проверьте на relay, что он запущен",
    "Бот не понял ответа. Перезапустите бота",
    "Протокол выключен: измените .env",
    "Имя осталось в {path}: исправьте вручную",
    "Задайте RELAY_CHECK_SNI={new} и повторите",
    "Проверьте сеть сервера и повторите",
    "Подробности — в журнале службы, смотрите bot.log",
    "Причина — в её журнале",
    "Освободите место на диске",
], ids=lambda text: text[:30])
def test_a_russian_instruction_is_caught(text: str) -> None:
    assert asks(text, "ru")


@pytest.mark.parametrize("text", [
    "Turn it on: sudo systemctl enable --now warp-routes",
    "The service did not start. systemctl status vpn-bot",
    "No result; see journalctl -u vpn-bot-deploy",
    "Run dpkg --configure -a first",
    "No ssh client: apt install openssh-client",
    "Load the module: modprobe amneziawg",
    "Change the address, then run netplan apply",
    "Update the relay: bash /opt/vpn-service/scripts/redeploy.sh",
    "Run {command} on the server",
    "On that relay (root) run one line",
    "Check on the relay that it is up",
    "The answer makes no sense. Restart the bot",
    "The protocol is off: edit .env",
    "{path} still has the name — fix it by hand",
    "Set RELAY_CHECK_SNI={new} and try again",
    "No answer: check the server's network",
    "It did not start, bot.log has the cause",
    "The disk is full: free some space",
], ids=lambda text: text[:30])
def test_an_english_instruction_is_caught(text: str) -> None:
    assert asks(text, "en")


@pytest.mark.parametrize(("language", "text"), [
    ("ru", "Бот проверит sshd -t и вернёт файл, если проверка не пройдёт"),
    ("ru", "донастройка пакетов: dpkg --configure -a"),
    ("ru", "ссылки, импортированные вручную"),
    ("ru", "✏️ Ввести вручную"),
    ("ru", "apt-get upgrade завершился с ошибкой: {error}"),
    ("ru", "Нажмите «🔄 Перезапустить бота» и подождите"),
    ("ru", "Перезапустить бота?"),
    ("ru", "Проверьте адрес и отправьте его ещё раз"),
    ("ru", "Добавьте ссылку в клиент или откройте файл конфигурации"),
    ("ru", "Конфиг на сервере не изменён"),
    ("en", "The bot checks it with sshd -t and puts the file back if it fails"),
    ("en", "apt-get upgrade failed: {error}"),
    ("en", "links imported by hand"),
    ("en", "Press «🔄 Restart the bot» and wait"),
    ("en", "Restart the bot?"),
    ("en", "Check the address and send it again"),
    ("en", "nothing changed on the server"),
], ids=lambda value: value[:30])
def test_what_the_bot_does_is_not_an_instruction(language: str, text: str) -> None:
    assert asks(text, language) == ""


def test_the_list_is_read_by_sections() -> None:
    source = f"# a comment\n\n{FOREVER}\nkey_a | why\n\n[another]\nkey_b | the screen\nkey_c\n"
    assert list(listed(source)) == [(FOREVER, "key_a", "why"), ("[another]", "key_b", "the screen"), ("[another]", "key_c", "")]


@pytest.mark.parametrize("reason", ["PR-12: the screen", "пока так", "исправим потом", "временно", "TODO"])
def test_a_promise_is_not_a_reason(reason: str) -> None:
    assert LATER.search(reason) and not LATER.search("секрет в .env, бот секреты не правит")
