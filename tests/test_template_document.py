"""The text format of templates, placeholders and single keys (services/template_document.py).

Pure: no database, no bot. What the editor does with it is tests/test_template_text_editor.py.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from i18n import use_locale
from services.key_templates import (
    FACTORY_MEMBERS,
    MEMBERS,
    MEMBERS_MAX,
    PLACEHOLDERS_MAX,
    BundleTemplate,
    Placeholder,
    TemplateMember,
)
from services.document_text import DocumentError
from services.template_document import (
    FILE_MAX_BYTES,
    PROBLEMS_MAX,
    Change,
    Problem,
    apply_document,
    decode,
    parse_placeholders_doc,
    parse_singles_doc,
    parse_template,
    placeholder_changes,
    placeholders_version,
    single_changes,
    singles_version,
    template_changes,
    template_version,
    write_placeholders,
    write_singles,
    write_template,
)

FAMILY = BundleTemplate(
    id=5, name="Семья", kind="basic", visibility="admins", members=(
        TemplateMember("xray_tcp", "direct", "{flag} Основной {rand}"),
        TemplateMember("hysteria2", "relay:ru1", None),
        TemplateMember("xray_http_multi", "relays:internal", "A | B # c"),
        TemplateMember("xray_http_base", "relays", " с пробелами "),
        TemplateMember("xray_http_antisib", "relays:external", "x\\y"),
    ),
    description="**Для дома** \\*\n\n# не комментарий | да\nстиль: расширенная\n  с отступом",
    description_en="[words](https://example.com/a_b) {protocols}",
)


def _keys(problems: list[Problem]) -> list[tuple[int | None, str | None]]:
    return [(problem.line, problem.error.key) for problem in problems]


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("template", [
    pytest.param(FAMILY, id="everything"),
    pytest.param(replace(FAMILY, description="", description_en="", members=()), id="empty"),
    pytest.param(BundleTemplate(id=1, name="extended", slug="extended", kind="extended",
                                members=FACTORY_MEMBERS["extended"], is_default=True), id="seeded"),
    pytest.param(replace(FAMILY, description="старое  \n\n\n\nописание\t"), id="description_of_another_time"),
])
def test_a_document_sent_back_untouched_changes_nothing(template: BundleTemplate, language: str) -> None:
    with use_locale(language):
        text = write_template(template, ["ru1", "he2"])
    # Read in another language than it was written in, and by an editor of another system.
    doc, problems = parse_template("\ufeff" + text.replace("\n", "\r\n"))
    assert not problems
    assert apply_document(doc, template) == template
    assert not template_changes(template, apply_document(doc, template))
    assert doc.version == template_version(template)


def test_the_example_of_the_docs_reads_as_it_says() -> None:
    doc, problems = parse_template("""\
шаблон: Семья
версия: 17
стиль: базовая
доступ: всем
описание: Для домашних устройств
и для дачи

vless      | напрямую       | {flag} Основной {rand}
Hysteria2  | напрямую       | {flag} Быстрый
# комментарий
VLESS      | Relay:RU1      | {flag} Через Россию
vless      | relay в РФ     |
xhttp–multi| все relay
""")
    assert not problems
    assert (doc.name, doc.version, doc.kind, doc.visibility) == ("Семья", "17", "basic", "approved")
    assert (doc.description, doc.description_en) == ("Для домашних устройств\nи для дачи", None)
    assert doc.members == (
        TemplateMember("xray_tcp", "direct", "{flag} Основной {rand}"),
        TemplateMember("hysteria2", "direct", "{flag} Быстрый"),
        TemplateMember("xray_tcp", "relay:ru1", "{flag} Через Россию"),
        TemplateMember("xray_tcp", "relays:internal", None),
        TemplateMember("xray_http_multi", "relays", None),
    )
    assert doc.line_of(2) == 11 and doc.line_of("kind") == 3


def test_a_new_template_has_the_safe_defaults_and_an_absent_field_stays() -> None:
    doc, problems = parse_template("template: Mine\n\nvless | direct |")
    assert not problems
    made = apply_document(doc, None)
    assert (made.id, made.name, made.kind, made.visibility, made.description) == (0, "Mine", "extended", "admins", "")
    kept = apply_document(doc, FAMILY)
    assert (kept.kind, kept.visibility, kept.description) == (FAMILY.kind, FAMILY.visibility, FAMILY.description)
    # An empty description is said: the automatic one.
    assert apply_document(parse_template("шаблон: Семья\nописание:\n")[0], FAMILY).description == ""


def test_every_error_is_found_at_once_with_its_line() -> None:
    _doc, problems = parse_template("\n".join([
        "стиль: красивая",              # 1
        "цвет: красный",                # 2
        "доступ: всем",                 # 3
        "доступ: админам",              # 4
        "vless | напрямую | ok",        # 5
        "shadowsocks | напрямую |",     # 6
        "vless | через луну |",         # 7
        "vless",                        # 8
        "что-то ещё",                   # 9
        "vless | relay:Плохое_имя |",   # 10
    ]))
    assert _keys(problems) == [
        (1, "tpl_doc_err_value"), (2, "tpl_doc_err_field"), (4, "tpl_doc_err_twice"), (6, "tpl_doc_err_member"),
        (7, "tpl_doc_err_route"), (8, "tpl_doc_err_columns"), (9, "tpl_doc_err_line"), (10, "tpl_doc_err_route"),
        (None, "tpl_doc_err_whole"),
    ]
    assert problems[2].error.params["first"] == 3
    _doc, many = parse_template("чепуха\n" * 5000)
    assert len(many) == PROBLEMS_MAX


def test_a_description_ends_where_something_else_begins() -> None:
    doc, problems = parse_template(
        "шаблон: А\nописание: раз\n  стиль: не поле\n\n  # три | четыре\nпять: шесть\nстиль: базовая\n\nvless | напрямую |")
    assert not problems and doc.kind == "basic" and len(doc.members) == 1
    assert doc.description == "раз\nстиль: не поле\n\n# три | четыре\nпять: шесть"
    # After an empty line a line without its indent is an error, not a silent part of the text.
    _doc, problems = parse_template("шаблон: А\nописание: раз\n\nvles напрямую")
    assert _keys(problems) == [(4, "tpl_doc_err_line")]


def test_what_changes_is_named() -> None:
    new = replace(FAMILY, name="Дом", kind="extended", description="", members=(
        FAMILY.members[1], replace(FAMILY.members[0], name=None), TemplateMember("hysteria2", "direct", "x")))
    changes = template_changes(FAMILY, new)
    assert [(c.what, c.name) for c in changes] == [
        ("field", "name"), ("field", "kind"), ("field", "description"),
        ("removed", "vless-xhttp-multi | relay в РФ"), ("removed", "vless-xhttp-base | все relay"),
        ("removed", "vless-xhttp-antisib | relay за рубежом"), ("added", "hysteria2 | напрямую"),
        ("renamed", "vless-tcp | напрямую"), ("order", ""),
    ]
    assert changes[1] == Change("field", "kind", "базовая", "расширенная")
    assert changes[-1].new.split("\n")[0] == "hysteria2 | relay:ru1"


def test_the_version_is_the_content() -> None:
    assert template_version(FAMILY) == template_version(replace(FAMILY, id=9, is_default=True))
    versions = {template_version(tpl) for tpl in (
        FAMILY, replace(FAMILY, name="x"), replace(FAMILY, kind="extended"), replace(FAMILY, visibility="approved"),
        replace(FAMILY, description="x"), replace(FAMILY, description_en="x"), replace(FAMILY, members=FAMILY.members[::-1]),
        replace(FAMILY, order="protocol"))}
    assert len(versions) == 8


# ── the settings ─────────────────────────────────────────────────────────────

PLACEHOLDERS = (Placeholder("city", "Хельсинки = дом", {"ru1": "Москва", "main": "#1"}), Placeholder("empty"))
SINGLES = {member: ("approved", None) for member in MEMBERS} | {"hysteria2": ("admins", "{flag} | {label}")}


@pytest.mark.parametrize("language", ["ru", "en"])
def test_the_settings_sent_back_untouched_change_nothing(language: str) -> None:
    with use_locale(language):
        placeholders, singles = write_placeholders(PLACEHOLDERS), write_singles(SINGLES)
    doc, problems = parse_placeholders_doc(placeholders)
    assert not problems and doc.placeholders == PLACEHOLDERS and doc.version == placeholders_version(PLACEHOLDERS)
    doc, problems = parse_singles_doc(singles)
    assert not problems and doc.singles == SINGLES and doc.version == singles_version(SINGLES)


def test_the_errors_of_the_settings_have_their_lines() -> None:
    _doc, problems = parse_placeholders_doc("версия: x\ncity = a\ncity = b\nпросто текст\ncity@ru1 = 1\ncity@ru1 = 2")
    assert _keys(problems) == [(3, "tpl_doc_err_twice"), (4, "tpl_doc_err_placeholder"), (6, "tpl_doc_err_twice")]
    _doc, problems = parse_singles_doc("vless | всем\nvless | всем |\nhysteria2 | соседям |\nhysteria2")
    assert _keys(problems) == [(2, "tpl_doc_err_twice"), (3, "tpl_doc_err_value"), (4, "tpl_doc_err_single"),
                               (None, "tpl_doc_err_whole")]
    many = "версия: x\n" + "\n".join(f"p{i} = 1" for i in range(PLACEHOLDERS_MAX + 5))
    assert _keys(parse_placeholders_doc(many)[1]) == [(PLACEHOLDERS_MAX + 2, "tpl_err_ph_many")]


def test_the_changes_of_the_settings() -> None:
    new = (Placeholder("empty", "!"), Placeholder("city", "Хельсинки = дом", {"main": "#1"}), Placeholder("fresh", "1"))
    assert [(c.what, c.name) for c in placeholder_changes(PLACEHOLDERS, new)] == [
        ("removed", "city@ru1"), ("added", "fresh"), ("renamed", "empty"), ("order", "")]
    changed = SINGLES | {"xray_tcp": ("admins", "x")}
    assert [(c.what, c.name, c.new) for c in single_changes(SINGLES, changed)] == [
        ("field", "vless-tcp", "админам"), ("renamed", "vless-tcp", "x")]


# ── files ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1251"])
def test_a_file_of_another_editor_is_read(encoding: str) -> None:
    text = "шаблон: Семья\nvless | напрямую |"
    doc, problems = parse_template(decode(text.encode(encoding)))
    assert not problems and doc.name == "Семья" and len(doc.members) == 1


@pytest.mark.parametrize(("data", "key"), [
    pytest.param(b"\x00\x01\x02PK\x03\x04", "tpl_doc_err_file_encoding", id="binary"),
    pytest.param(b"\xff\xfe\x00", "tpl_doc_err_file_encoding", id="broken_utf16"),
    pytest.param(b"x" * (FILE_MAX_BYTES + 1), "tpl_doc_err_file_size", id="too_large"),
])
def test_what_is_not_a_text_is_refused(data: bytes, key: str) -> None:
    with pytest.raises(DocumentError) as refused:
        decode(data)
    assert refused.value.key == key


def test_the_largest_template_fits_the_file() -> None:
    members = tuple(TemplateMember(member, f"relay:{'r' * 30}{i}", "🇫🇮" * 60) for member in MEMBERS for i in range(8))
    assert len(members) == MEMBERS_MAX
    text = write_template(replace(FAMILY, members=members, description="я" * 3000, description_en="я" * 3000), [])
    assert len(text.encode()) < FILE_MAX_BYTES
    assert apply_document(parse_template(text)[0], None).members == members
