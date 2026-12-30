"""scripts/vpn-bot-site-events: the schedule, the marks, the check of all the years ahead.

The rules of the format (deploy/site-events-kit/): what a page shows at a moment, what is refused
and with which code, that nothing of the future gets into a finished page. The helper runs in this
process; one test starts it the way vpn-bot-site does.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tracemalloc
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from site_events_fakes import EV, EVENTS_HELPER, SCHEDULE, SITE, TEMPLATE, news

PAGE = '<!--ev:each kind="news"-->[{{title}}]<!--ev:empty-->none<!--ev:end-->'
START = "2027-03-01T00:00Z"
NOW = "2027-01-01T00:00Z"


def make(base: Path, events: list[Any], page: str = PAGE, **top: Any) -> Path:
    (base / "_events").mkdir(parents=True, exist_ok=True)
    (base / "index.html").write_text(page, encoding="utf-8")
    (base / "plain.html").write_text("<p>{{not a mark}}</p>", encoding="utf-8")
    (base / SCHEDULE).write_text(json.dumps({"version": 1, "events": events, **top}), encoding="utf-8")
    return base


def page_at(base: Path, at: str) -> str:
    return str(EV.render_all(EV.load_site(base), EV.parse_time(at, "at"))["index.html"].decode())


def codes(base: Path) -> list[str]:
    """The codes of the refusal: one for each mistake, the innermost phrase of a nested one."""
    with pytest.raises(EV.Bad) as caught:
        EV.survey(EV.load_site(base), EV.parse_time(NOW, "now"))
    found = []
    for said in caught.value.args:
        assert isinstance(said, EV.Msg), said
        found.append(said.args["exc"].msg if said.msg == "ev_placed" else said.msg)
    return found


def one(**fields: Any) -> dict[str, Any]:
    return news("a", fields.pop("start", START), "T-a", **fields)


# ── what a page shows ────────────────────────────────────────────────────────
def test_the_life_of_an_event(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one(end="2h", announce="7d", hide="30d")], "<!--ev:each-->{{state}}<!--ev:empty-->-<!--ev:end-->")
    seen = {at: page_at(base, at) for at in ("2027-02-21T23:59Z", "2027-02-22T00:00Z", "2027-02-28T23:59Z", "2027-03-01T00:00Z",
                                             "2027-03-01T01:59Z", "2027-03-01T02:00Z", "2027-03-31T01:59Z", "2027-03-31T02:00Z")}
    assert list(seen.values()) == ["-", "upcoming", "upcoming", "active", "active", "past", "past", "-"]


def test_a_repeat_keeps_the_end_of_a_month_or_the_weekday(tmp_path: Path) -> None:
    base = make(tmp_path / "m", [one(start="2027-01-31T00:00Z", repeat={"every": "1 month", "until": "2027-04-30T00:00Z"})])
    assert [e.id for e in EV.load_schedule(base / SCHEDULE).events] == ["a-20270131", "a-20270228", "a-20270331", "a-20270430"]
    base = make(tmp_path / "w", [one(start="2026-12-08T03:00Z", repeat={"every": "3 months", "until": "2036-12-31T00:00Z", "same_weekday": True})])
    events = EV.load_schedule(base / SCHEDULE).events
    assert len(events) == 41 and {(e.start.weekday(), (e.start.day - 1) // 7) for e in events} == {(1, 1)}


def test_updates_appear_one_by_one(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one(end="2h", updates=[{"at": "0m", "text": "one"}, {"at": "1h", "text": "two"}])],
                '<!--ev:each--><!--ev:updates order="asc"-->{{text}};<!--ev:end--><!--ev:empty--><!--ev:end-->')
    assert (page_at(base, "2027-03-01T00:30Z"), page_at(base, "2027-03-01T01:00Z")) == ("one;", "one;two;")


def test_days_drops_old_events(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one()], '<!--ev:each days="90"-->x<!--ev:empty-->-<!--ev:end-->')
    assert (page_at(base, "2027-05-29T23:59Z"), page_at(base, "2027-05-30T00:00Z")) == ("x", "-")


def test_the_offset_and_the_months_of_the_language(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one(start="2027-02-28T22:30Z")], "<!--ev:each-->{{start|%-d %B %Y, %H:%M}}<!--ev:empty--><!--ev:end-->",
                lang="ru", utc_offset="+03:00")
    assert page_at(base, "2027-04-01T00:00Z") == "1 марта 2027, 01:30"


def test_a_text_cannot_become_markup(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [news("a", START, '<script>alert("x")</script>')])
    assert "<script" not in page_at(base, "2027-04-01T00:00Z")


# ── when it changes next ─────────────────────────────────────────────────────
@pytest.mark.parametrize(("page", "top", "now", "expected"), [
    pytest.param(PAGE, {}, NOW, "2027-03-01T00:00:00Z", id="an event"),
    pytest.param(PAGE, {}, "2027-03-01T00:00Z", None, id="never again"),
    pytest.param('<!--ev:each days="90"-->x<!--ev:empty-->-<!--ev:end-->', {}, START, "2027-05-30T00:00:00Z", id="days"),
    pytest.param('<!--ev:now format="%Y"-->x<!--ev:end-->', {}, "2027-03-02T10:00Z", "2028-01-01T00:00:00Z", id="the year"),
    pytest.param('<!--ev:now format="%Y"-->x<!--ev:end-->', {"utc_offset": "+03:00"}, "2027-03-02T10:00Z", "2027-12-31T21:00:00Z", id="the year there"),
    pytest.param('<!--ev:now format="%B %Y"-->x<!--ev:end-->', {}, "2027-12-02T10:00Z", "2028-01-01T00:00:00Z", id="the month"),
    pytest.param('<!--ev:now format="%-d.%m"-->x<!--ev:end-->', {}, "2027-02-28T10:00Z", "2027-03-01T00:00:00Z", id="the day"),
    pytest.param('<!--ev:now format="%H:%M"-->x<!--ev:end-->', {}, "2027-02-28T23:59:30Z", "2027-03-01T00:00:00Z", id="the minute"),
    pytest.param('<!--ev:now format="const"-->x<!--ev:end-->', {}, START, None, id="no time in it"),
])
def test_the_next_change(tmp_path: Path, page: str, top: dict[str, Any], now: str, expected: str | None) -> None:
    loaded = EV.load_site(make(tmp_path / "s", [one()], page, **top))
    at = EV.parse_time(now, "now")
    assert EV.iso(EV.next_change(loaded, at, EV.render_all(loaded, at))) == expected


def test_a_boundary_that_shows_nothing_new_is_no_change(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one(announce="7d", end="2h", components=["api"]), news("b", "2027-06-01T00:00Z", "T-b")],
                '<!--ev:each kind="news" state="past"-->[{{title}}]<!--ev:empty-->none<!--ev:end-->')
    loaded = EV.load_site(base)
    at = EV.parse_time("2027-02-01T00:00Z", "now")
    assert EV.iso(EV.next_change(loaded, at, EV.render_all(loaded, at))) == "2027-03-01T02:00:00Z"


# ── what is refused ──────────────────────────────────────────────────────────
@pytest.mark.parametrize(("events", "code"), [
    pytest.param([one(anounce="7d")], "ev_unknown_keys", id="a typo in a key"),
    pytest.param([one(start="2027-03-01T00:00")], "ev_bad_time", id="no zone"),
    pytest.param([one(start="2027-02-30T00:00Z")], "ev_no_such_time", id="30 February"),
    pytest.param([one(), one()], "ev_id_twice", id="an id twice"),
    pytest.param([one(end="2027-02-01T00:00Z")], "ev_end", id="ends before it starts"),
    pytest.param([one(announce="2027-04-01T00:00Z")], "ev_announce", id="announced later"),
    pytest.param([one(hide="2027-02-01T00:00Z")], "ev_hide", id="hidden before"),
    pytest.param([one(repeat={"every": "1 day", "until": "9999-01-01T00:00Z"})], "ev_too_many_events", id="endless"),
    pytest.param([one(repeat={"every": "9999 years", "until": "9999-12-31T00:00Z"})], "ev_past_calendar", id="past the calendar"),
    pytest.param([one(end="99999d", start="9990-01-01T00:00Z")], "ev_past_calendar", id="ends past the calendar"),
    pytest.param([one(repeat={"every": "1 week", "until": "2028-01-01T00:00Z", "same_weekday": True})], "ev_every", id="a weekday of weeks"),
    pytest.param([one(text={"past": "x"})], "ev_text_states", id="one state of the text"),
    pytest.param([one(text=5)], "ev_text_type", id="a number as the text"),
    pytest.param([one(fields={"title": "x"})], "ev_fields", id="a taken field"),
    pytest.param([one(updates=[{"at": "2h", "text": "x"}, {"at": "1h", "text": "y"}])], "ev_updates_order", id="updates out of order"),
    pytest.param(["x"], "ev_not_object", id="not an object"),
    pytest.param([{**one(), "id": "Not OK"}], "ev_bad_id", id="a bad id"),
    pytest.param([{**one(), "kind": ["news"]}], "ev_kind", id="a list as the kind"),
])
def test_a_mistake_in_the_schedule(tmp_path: Path, events: list[Any], code: str) -> None:
    assert codes(make(tmp_path / "s", events)) == [code]


@pytest.mark.parametrize(("raw", "code"), [
    pytest.param(b"{oops", "ev_not_json", id="not json"),
    pytest.param(b"\xff\xfe{}", "ev_not_json", id="not utf-8"),
    pytest.param(b"[" * 200_000, "ev_not_json", id="too deep"),
    pytest.param(b'{"version": 1, "version": 1, "events": []}', "ev_key_twice", id="a key twice"),
    pytest.param(b'{"version": 2, "events": []}', "ev_schedule_shape", id="another version"),
    pytest.param(b'{"version": 1, "events": [], "zone": "x"}', "ev_unknown_top_keys", id="an unknown key"),
    pytest.param(b'{"version": 1, "events": [], "lang": ["en"]}', "ev_lang", id="a list as the language"),
    pytest.param(b'{"version": 1, "events": [], "utc_offset": "+25:00"}', "ev_offset", id="no such offset"),
    pytest.param(b'{"version": 1, "events": [{"title": "\\ud800"}]}', "ev_not_json", id="half a character"),
])
def test_a_broken_schedule_file(tmp_path: Path, raw: bytes, code: str) -> None:
    base = make(tmp_path / "s", [])
    (base / SCHEDULE).write_bytes(raw)
    assert codes(base) == [code]


@pytest.mark.parametrize(("page", "code"), [
    pytest.param('<!--ev:each kind="news"-->x', "ev_not_closed", id="not closed"),
    pytest.param("<!--ev:end-->", "ev_misplaced", id="an end alone"),
    pytest.param("<!--ev:loop-->x<!--ev:end-->", "ev_unknown_mark", id="an unknown mark"),
    pytest.param("<!--ev:each kind=news-->x<!--ev:end-->", "ev_attr", id="no quotes"),
    pytest.param('<!--ev:each kind="a" kind="b"-->x<!--ev:end-->', "ev_attr_twice", id="an attribute twice"),
    pytest.param('<!--ev:each when="now"-->x<!--ev:end-->', "ev_bad_attrs", id="an unknown attribute"),
    pytest.param('<!--ev:each state="done"-->x<!--ev:end-->', "ev_state", id="an unknown state"),
    pytest.param('<!--ev:each limit="0"-->x<!--ev:end-->', "ev_number", id="limit 0"),
    pytest.param('<!--ev:each order="up"-->x<!--ev:end-->', "ev_order", id="an unknown order"),
    pytest.param("<!--ev:each-->{{body}}<!--ev:empty--><!--ev:end-->", "ev_no_value", id="no such value"),
    pytest.param("<!--ev:each-->{{title|%Y}}<!--ev:empty--><!--ev:end-->", "ev_format_text", id="a format of a text"),
    pytest.param("<!--ev:each-->{{start|%Q}}<!--ev:empty--><!--ev:end-->", "ev_format", id="an unknown format"),
    pytest.param("<!--ev:each-->x<!--ev:empty-->{{title}}<!--ev:end-->", "ev_empty_values", id="a value of nothing"),
    pytest.param("<!--ev:each-->x<!--ev:empty--><!--ev:end--><!--ev:each", "ev_open_mark", id="an open mark"),
    pytest.param("<p>no marks</p>", "ev_no_marks", id="no marks"),
    pytest.param(f'<a href="nope.html">x</a>{PAGE}', "ev_dead_link", id="a dead link"),
    pytest.param(f'<a href="#nope">x</a>{PAGE}', "ev_dead_anchor", id="a dead anchor"),
    pytest.param(f'<a href="http://[bad">x</a>{PAGE}', "ev_bad_link", id="a broken link"),
])
def test_a_mistake_in_a_page(tmp_path: Path, page: str, code: str) -> None:
    assert codes(make(tmp_path / "s", [one()], page)) == [code]


def test_a_mistake_years_ahead_is_found_today(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one(fields={"link": "plain.html"}), news("far", "2036-01-01T00:00Z", "T", fields={"link": "gone.html"})],
                '<!--ev:each limit="1"--><a href="{{link}}">x</a><!--ev:empty--><!--ev:end-->')
    assert codes(base) == ["ev_dead_link"]


def test_a_page_that_grows_past_the_limit_is_found_today(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(EV, "MAX_FILE", 5000)
    base = make(tmp_path / "s", [one(repeat={"every": "1 month", "until": "2028-01-01T00:00Z"}, text="x" * 1000)],
                "<!--ev:each-->{{text}}<!--ev:empty--><!--ev:end-->")
    assert codes(base) == ["ev_page_too_big"]


@pytest.mark.parametrize("page", [
    pytest.param("<!--ev:each-->{{text}}<!--ev:empty--><!--ev:end-->", id="many events"),
    pytest.param("<!--ev:each limit=\"1\"-->" + "{{text}}" * 60 + "<!--ev:empty--><!--ev:end-->", id="many values"),
    pytest.param("<!--ev:each limit=\"1\"--><!--ev:updates-->" + "{{text}}" * 60 + "<!--ev:end--><!--ev:empty--><!--ev:end-->", id="many updates"),
])
def test_a_page_too_big_is_refused_before_it_fills_the_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page: str) -> None:
    """Each of these would be 12 MB: the refusal comes with the first piece past the limit."""
    monkeypatch.setattr(EV, "MAX_FILE", 100_000)
    long = "x" * 200_000
    event = one(repeat={"every": "1 day", "until": "2027-04-29T00:00Z"}, text=long, updates=[{"at": f"{n}m", "text": "y" * 4000} for n in range(50)])
    loaded = EV.load_site(make(tmp_path / "s", [event], page))
    tracemalloc.start()
    try:
        with pytest.raises(EV.Bad) as caught:
            EV.render_all(loaded, EV.parse_time("2027-06-01T00:00Z", "at"))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert caught.value.args[0].msg == "ev_page_too_big"
    assert peak < 2_000_000, peak


@pytest.mark.parametrize(("start", "repeat", "days"), [
    # The second Tuesday, the first of the month and the 29th of February by the clock of the
    # start; in UTC each of them is another day.
    pytest.param("2027-03-09T00:30+03:00", {"every": "3 months", "same_weekday": True},
                 ["2027-03-09", "2027-06-08", "2027-09-14", "2027-12-14"], id="weekday, east"),
    pytest.param("2027-03-09T23:30-05:00", {"every": "3 months", "same_weekday": True},
                 ["2027-03-09", "2027-06-08", "2027-09-14", "2027-12-14"], id="weekday, west"),
    pytest.param("2027-03-01T00:30+03:00", {"every": "1 month"}, ["2027-03-01", "2027-04-01", "2027-05-01"], id="day of the month, east"),
    pytest.param("2027-01-31T23:30-05:00", {"every": "1 month"}, ["2027-01-31", "2027-02-28", "2027-03-31"], id="day of the month, west"),
    pytest.param("2028-02-29T00:30+03:00", {"every": "2 years"}, ["2028-02-29", "2030-02-28", "2032-02-29"], id="years"),
    pytest.param("2027-03-09T21:30Z", {"every": "3 months", "same_weekday": True}, ["2027-03-09", "2027-06-08"], id="UTC"),
])
def test_a_repeat_is_counted_by_the_calendar_of_its_start(tmp_path: Path, start: str, repeat: dict[str, Any], days: list[str]) -> None:
    own = datetime.fromisoformat(start)
    base = make(tmp_path / "s", [one(start=start, end="2h", repeat={**repeat, "until": days[-1] + start[10:]})])
    events = EV.load_site(base).schedule.events
    assert [e.start.astimezone(own.tzinfo).isoformat() for e in events] == [
        datetime.fromisoformat(day + start[10:]).isoformat() for day in days]
    assert {e.end - e.start for e in events} == {timedelta(hours=2)}
    assert {e.start.utcoffset() for e in events} == {timedelta(0)}


@pytest.mark.parametrize(("link", "head", "ok"), [
    pytest.param("blog", "", True, id="a folder without a slash"),
    pytest.param("blog/", "", True, id="a folder"),
    pytest.param("/blog/#post", "", True, id="an anchor in a folder"),
    pytest.param("blog#post", "", True, id="an anchor in a folder without a slash"),
    pytest.param("../../blog//index.html?x=1", "", True, id="above the top and two slashes"),
    pytest.param(" plain.html ", "", True, id="spaces around"),
    pytest.param("index.html", '<base href="/blog/">', True, id="a base"),
    pytest.param("post.html", '<base href="/blog/">', False, id="a base without such a page"),
    pytest.param("css", "", False, id="a folder without a page"),
    pytest.param("mailto:a@example.com", "", True, id="mail"),
])
def test_a_link_goes_where_nginx_takes_it(tmp_path: Path, link: str, head: str, ok: bool) -> None:
    base = make(tmp_path / "s", [one()], f'{head}<a href="{link}">x</a>{PAGE}')
    for rel, body in (("blog/index.html", '<p id="post"></p>'), ("css/a.css", "p{}")):
        (base / rel).parent.mkdir()
        (base / rel).write_text(body, encoding="utf-8")
    if ok:
        assert EV.survey(EV.load_site(base), EV.parse_time(NOW, "now")).events == 1
    else:
        assert codes(base) == ["ev_dead_link"]


@pytest.mark.parametrize(("fmt", "missing"), [("%Y", "2028"), ("%m", "07")])
@pytest.mark.parametrize("events", [pytest.param([], id="no events"), pytest.param([one()], id="after the last event")])
def test_the_calendar_after_the_last_event_is_checked_too(tmp_path: Path, events: list[Any], fmt: str, missing: str) -> None:
    base = make(tmp_path / "s", events, f'{PAGE}<a href="<!--ev:now format="{fmt}"--><!--ev:end-->.html">x</a>')
    names = {f"{n:02d}" for n in range(1, 13)} | {"2027", "2028", "2029"}
    for name in names:
        (base / f"{name}.html").write_text("x", encoding="utf-8")
    whole = EV.survey(EV.load_site(base), EV.parse_time(NOW, "now"))
    # It is checked, and it is no change of the schedule: that one ends with its last event.
    assert EV.iso(whole.last_change) == ("2027-03-01T00:00:00Z" if events else "2027-01-01T00:00:00Z")
    (base / f"{missing}.html").unlink()
    assert codes(base) == ["ev_dead_link"]


@pytest.mark.parametrize(("fmt", "names", "missing"), [
    pytest.param("%d", range(1, 32), "31", id="day"),
    pytest.param("%H", range(24), "23", id="hour"),
    pytest.param("%M", range(60), "59", id="minute"),
])
def test_every_day_hour_and_minute_of_the_calendar_is_checked(tmp_path: Path, fmt: str, names: range, missing: str) -> None:
    base = make(tmp_path / "s", [], f'{PAGE}<a href="<!--ev:now format="{fmt}"--><!--ev:end-->.html">x</a>')
    for n in names:
        (base / f"{n:02d}.html").write_text("x", encoding="utf-8")
    found = EV.survey(EV.load_site(base), EV.parse_time(NOW, "now"))
    assert found.changes == 0 and EV.iso(found.last_change) == NOW.replace("Z", ":00Z")    # no change of the schedule
    (base / f"{missing}.html").unlink()
    assert codes(base) == ["ev_dead_link"]


@pytest.mark.parametrize(("body", "code"), [
    pytest.param('<a href="x%d.html">x</a>', "ev_dead_link", id="dead links"),
    pytest.param('<a href="#a%d">x</a>', "ev_dead_anchor", id="dead anchors"),
    pytest.param('<a href="http://[%d">x</a>', "ev_bad_link", id="bad links"),
])
def test_mistakes_are_kept_only_as_far_as_they_are_told(tmp_path: Path, body: str, code: str) -> None:
    base = make(tmp_path / "s", [])
    (base / "plain.html").write_text("".join(body % n for n in range(1000)), encoding="utf-8")
    assert codes(base) == [code] * EV.MAX_FOUND
    rc, answer = run("check", str(base))
    assert rc == EV.EXIT_REFUSED and len(answer["blocking"]) == EV.MAX_ERRORS + 1
    assert answer["blocking"][-1] == "and at least 180 more like these"


def test_warnings_of_the_pages_do_not_crowd_out_those_of_the_site(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [])
    (base / "plain.html").write_text("".join(f'<img src="https://example.com/{n}">' for n in range(1000)), encoding="utf-8")
    said = EV.survey(EV.load_site(base), EV.parse_time(NOW, "now")).warnings
    assert len(said) == EV.MAX_ERRORS + 2 and "less than a year" in said[0] and said[-1] == "and at least 180 more like these"


def test_a_site_that_needs_too_much_memory_is_refused_in_words(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [])
    (base / "_events/schedule.json").write_text('{"version":1,"events":[' + "{}," * 500_000 + "{}]}", encoding="utf-8")
    text = EVENTS_HELPER.read_text(encoding="utf-8")
    small = tmp_path / "helper"
    assert text.count("MAX_MEMORY = 200 << 20") == 1
    small.write_text(text.replace("MAX_MEMORY = 200 << 20", "MAX_MEMORY = 40 << 20"), encoding="utf-8")
    proc = subprocess.run([sys.executable, "-I", str(small), "check", str(base), "--json"], capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == EV.EXIT_REFUSED, proc.stderr
    assert json.loads(proc.stdout)["blocking"] == ["the site with its schedule needs more than 40 MiB of memory: fewer or smaller pages are needed"]


@pytest.mark.parametrize("link", ["#part-1", "#part%2D1", "#%D1%87%D0%B0%D1%81%D1%82%D1%8C", "#часть", "#100%", "#top"])
def test_an_anchor_is_found_as_a_browser_finds_it(tmp_path: Path, link: str) -> None:
    base = make(tmp_path / "s", [one()], f'<a href="{link}">x</a><p id="part-1"></p><p id="часть"></p><p id="100%"></p>{PAGE}')
    assert EV.survey(EV.load_site(base), EV.parse_time(NOW, "now")).events == 1


@pytest.mark.parametrize("rel", [".htaccess", "run.php", "_events/notes.txt", "with space.html", "data.json"])
def test_a_file_that_does_not_belong(tmp_path: Path, rel: str) -> None:
    base = make(tmp_path / "s", [one()])
    (base / rel).write_text("x")
    assert len(codes(base)) == 1


def test_a_link_in_place_of_a_file(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one()])
    (base / SCHEDULE).unlink()
    (base / SCHEDULE).symlink_to("/etc/hostname")
    assert codes(base) == ["ev_not_regular"]


def test_the_limits_are_those_of_an_archive() -> None:
    assert (EV.MAX_FILES, EV.MAX_FILE, EV.MAX_TOTAL, EV.MAX_DEPTH, EV.MAX_PATH, EV.MAX_SCHEDULE) == (
        SITE.MAX_FILES, SITE.MAX_FILE_BYTES, SITE.MAX_TOTAL_BYTES, SITE.MAX_DEPTH, SITE.MAX_PATH, SITE.MAX_SCHEDULE_BYTES)
    assert (EV.STATIC_EXT, EV.JUNK, EV.MARKED_EXT, EV.SCHEDULE) == (SITE.STATIC_EXT, SITE.JUNK_FILES, SITE.MARKED_EXT, SITE.SCHEDULE)
    assert f"^{EV.NAME_RE.pattern}$" == SITE._NAME_RE.pattern


# ── the process ──────────────────────────────────────────────────────────────
def run(*args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run([sys.executable, "-I", str(EVENTS_HELPER), *args, "--json"], capture_output=True, text=True, timeout=60, check=False)
    return proc.returncode, json.loads(proc.stdout or "{}")


def test_build_writes_the_site_of_the_moment_and_its_source(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one(), news("b", "2035-01-01T00:00Z", "Secret of 2035")])
    out, source = tmp_path / "out", tmp_path / "source"
    rc, answer = run("build", str(base), "--at", "2027-04-01T00:00Z", "--out", str(out), "--source", str(source))
    assert rc == 0 and list(answer["pages"]) == ["index.html"]
    assert {p.name: p.read_text() for p in out.iterdir()} == {"index.html": "[T-a]", "plain.html": "<p>{{not a mark}}</p>"}
    assert sorted(str(p.relative_to(source)) for p in source.rglob("*") if p.is_file()) == [SCHEDULE, "index.html"]
    assert {p.stat().st_mode & 0o077 for p in source.rglob("*")} == {0}, "the schedule is the future of the site: root's alone"
    assert "Secret" not in json.dumps(answer)
    rc, answer = run("render", str(source), "--at", "2035-01-01T00:00Z", "--out", str(tmp_path / "later"))
    assert rc == 0 and answer["next_change"] is None and (tmp_path / "later/index.html").read_text() == "[Secret of 2035][T-a]"


def test_it_never_writes_into_a_directory_that_is_there(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one()])
    (tmp_path / "docroot").mkdir()
    for verb in ("build", "render"):
        rc, answer = run(verb, str(base), "--at", NOW, "--out", str(tmp_path / "docroot"))
        assert (rc, answer["error"]) == (5, "cannot")
    assert list((tmp_path / "docroot").iterdir()) == []


def test_exit_codes_and_the_codes_of_the_texts(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one()], f'<a href="a.html">1</a><a href="b.html">2</a>{PAGE}')
    rc, answer = run("check", str(base), "--at", NOW)
    assert rc == 3 and [m["msg"] for m in answer["blocking_msgs"]] == ["ev_dead_link", "ev_dead_link"]
    assert run("check", str(base), "--at", "yesterday")[0] == 3
    assert run("check")[0] == 2


def test_a_schedule_too_heavy_for_the_time_is_refused(tmp_path: Path) -> None:
    base = make(tmp_path / "s", [one()])
    with pytest.raises(EV.Bad) as caught:
        EV.survey(EV.load_site(base), EV.parse_time(NOW, "now"), max_seconds=-1.0)
    assert caught.value.args[0].msg == "ev_too_slow"


def test_the_template_passes_its_own_check() -> None:
    found = EV.survey(EV.load_site(TEMPLATE), EV.parse_time("2026-12-30T00:00Z", "now"))
    assert found.events > 50 and found.changes > 100 and EV.iso(found.last_change) > "2036"
    assert [w.msg for w in found.warnings] == ["ev_example"], "only: put your own name there"
