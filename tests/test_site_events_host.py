"""scripts/vpn-bot-site with a schedule in the archive, on the fake host of site_events_fakes.py.

What an archive may bring and what never reaches the docroot; the plan of a moment and the apply
of the same one; the source moving with the tree through every failure; the ticks: when they do
nothing, what they replace, when they pause; and an archive without a schedule, which is planned,
sealed and recorded as before all this.
"""

from __future__ import annotations

import hashlib
import json
import os
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from site_events_fakes import (
    EV,
    PAGES,
    SCHEDULE,
    SITE,
    STATE_DIR,
    TEMPLATE,
    EventsHost,
    load,
    news,
    schedule,
    shown,
    site,
    text_of,
    years,
)
from site_fakes import DOCROOT, ROOT, SITE_V1, SITE_V2, tar_gz_bytes, zip_bytes

from i18n import use_locale
from services.service_text import say
from services.site import SITE_HELPER
from services.wizard import PLAN_TTL

pytestmark = [pytest.mark.timeout(240)]

ALPHA, BETA, GAMMA = "Alpha is out", "Beta is out", "Gamma of the future"
SECRETS = ("_events", "schedule", "ev:", GAMMA, "2035", "Later words")


@pytest.fixture
def host(tmp_path: Path) -> EventsHost:
    return EventsHost(tmp_path)


@pytest.fixture
def scheduled(host: EventsHost) -> EventsHost:
    """The site of site_events_fakes.site() live since 2031-01-01."""
    rc, result = host.deploy(zip_bytes(site()))
    assert rc == 0, result
    return host


def plan(host: EventsHost, files: dict[str, bytes], run_id: int = 1) -> tuple[int, dict[str, Any]]:
    digest = host.upload(zip_bytes(files))
    return host.helper("plan", "deploy", "--run", str(run_id), "--digest", digest)[:2]


def blocking(answer: dict[str, Any]) -> list[str]:
    return [code["msg"] for code in answer.get("blocking_msgs") or [] if code]


# ── an archive without a schedule ────────────────────────────────────────────
def test_an_ordinary_archive_is_planned_and_recorded_as_before(host: EventsHost) -> None:
    """The hashes are what the helper of v3.10.1 (563edfa) said on this very host: the seal of the
    plan and its whole JSON but the two values with the time in them."""
    rc, answer = plan(host, SITE_V2)
    assert rc == 0
    assert answer["sha256"] == "1890e7e2ea4da27738461812ae4662dd8827fd6f4323f6e275418889773934ad"
    del answer["release_id"], answer["new"]["archive"]
    assert hashlib.sha256(json.dumps(answer, sort_keys=True).encode()).hexdigest() == "110587d61eb05c46120387c172d0c798b4578dcd8cffc9c8c3d7f51598f19a56"
    assert host.helper("apply", "--run", "1", "--expect-plan", answer["sha256"])[0] == 0
    assert host.helper("verify", "--run", "1")[0] == 0 and host.helper("commit", "--run", "1")[0] == 0
    assert host.tree() == SITE_V2
    state = host.state()
    assert sorted(state["current"]) == ["archive", "bytes", "deployed_at", "files", "pages", "release", "run", "source", "tree"]
    assert sorted(state["releases"][0]) == ["archive", "bytes", "deployed_at", "files", "id", "kind", "pages", "source", "stored_at", "tree"]
    assert sorted(p.name for p in host.file(STATE_DIR).iterdir()) == ["journal.json", "releases", "state.json", "work"]


def test_a_site_deployed_before_the_update_is_left_alone(host: EventsHost) -> None:
    assert host.deploy(zip_bytes(SITE_V2))[0] == 0
    before = host.everything()
    log = host.file("/var/log/vpn-bot-site.log").read_bytes()
    assert host.tick("2040-01-01T00:00:00Z") == {"ok": True, "did": "nothing", "why": "off"}
    assert host.everything() == before
    assert host.file("/var/log/vpn-bot-site.log").read_bytes() == log, "288 runs a day must not grow the log"
    assert host.helper("status")[1]["events"] is None


# ── what an archive may bring ────────────────────────────────────────────────
def _link(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.create_system, info.external_attr = 3, 0o120777 << 16
    return info


def _tar_link(name: str) -> bytes:
    info = tarfile.TarInfo(name)
    info.type, info.linkname = tarfile.SYMTYPE, "/etc/hostname"
    return tar_gz_bytes(PAGES, members=[(info, None)])


@pytest.mark.parametrize(("make", "code"), [
    pytest.param(lambda: zip_bytes({**site(), "data.json": b"{}"}), "not_static_file_site", id="json at the top"),
    pytest.param(lambda: zip_bytes({**PAGES, "blog/_events/schedule.json": schedule()}), "not_static_file_site", id="a schedule in a folder"),
    pytest.param(lambda: zip_bytes({**site(), "blog/_events/schedule.json": schedule()}), "not_static_file_site", id="two schedules"),
    pytest.param(lambda: zip_bytes({**PAGES, "a/b/_events/schedule.json": schedule()}), "not_static_file_site", id="a schedule deeper"),
    pytest.param(lambda: zip_bytes({**site(), "_events/schedule.json.bak": b"x"}), "not_static_file_site", id="a copy beside it"),
    pytest.param(lambda: zip_bytes({**site(), "_events/notes.txt": b"x"}), "events_dir_only_schedule", id="notes beside it"),
    pytest.param(lambda: zip_bytes({**site(), "_events/old/a.html": b"x"}), "events_dir_only_schedule", id="a folder beside it"),
    pytest.param(lambda: zip_bytes({**PAGES, "_events/notes.txt": b"x"}), "events_dir_only_schedule", id="notes alone"),
    pytest.param(lambda: zip_bytes({**PAGES, "_events/": b""}), "events_dir_no_schedule", id="an empty _events"),
    pytest.param(lambda: zip_bytes(PAGES, extra=[_link(SCHEDULE)]), "symlink_2", id="a link as the schedule"),
    pytest.param(lambda: _tar_link(SCHEDULE), "symlink_3", id="a link in a tar"),
    pytest.param(lambda: zip_bytes(PAGES), "marks_without_schedule", id="marks without a schedule"),
    pytest.param(lambda: zip_bytes({**site(), "js/a.js": b"/* <!-- ev:each --> */"}), "marks_only_in_pages", id="a mark in a script"),
    pytest.param(lambda: zip_bytes({**PAGES, SCHEDULE: b"{oops"}), "ev_not_json", id="a broken schedule"),
])
def test_an_archive_that_is_refused_changes_nothing(host: EventsHost, make: Any, code: str) -> None:
    before = host.everything()
    digest = host.upload(make())
    rc, answer, _ = host.helper("plan", "deploy", "--run", "1", "--digest", digest)
    assert rc == 3 and blocking(answer) == [code], answer
    assert host.everything() == before and host.tree() == SITE_V1
    assert not host.file(f"{STATE_DIR}/work/1").exists()


@pytest.mark.parametrize("pack", [zip_bytes, tar_gz_bytes], ids=["zip", "tar.gz"])
def test_a_schedule_past_its_limit_is_refused(host: EventsHost, monkeypatch: pytest.MonkeyPatch, pack: Any) -> None:
    monkeypatch.setattr(SITE, "MAX_SCHEDULE_BYTES", 100)
    rc, answer, _ = host.helper("plan", "deploy", "--run", "1", "--digest", host.upload(pack(site())))
    assert rc == 3 and blocking(answer) == ["more_than_bytes"]


@pytest.mark.parametrize("data", [
    pytest.param(lambda: zip_bytes({f"my-site/{rel}": body for rel, body in site().items()}), id="zip in a folder"),
    pytest.param(lambda: tar_gz_bytes({f"./{rel}": body for rel, body in site().items()}), id="tar.gz with ./"),
    pytest.param(lambda: zip_bytes({**site(), "_events/.DS_Store": b"x", "__MACOSX/_events/._schedule.json": b"x"}), id="zip of a mac"),
])
def test_nothing_of_the_schedule_reaches_the_docroot(host: EventsHost, data: Any) -> None:
    rc, result = host.deploy(data())
    assert rc == 0, result
    assert host.tree() == shown()
    assert not [s for s in SECRETS if s in text_of(host.tree())]
    assert host.pool() == ["/", "/about.html", "/news.html"]
    (source,) = host.sources()
    top = host.file(f"{STATE_DIR}/sources")
    assert {p.stat().st_mode & 0o077 for p in [top, *top.rglob("*")]} == {0}
    assert sorted(host.tree(f"{STATE_DIR}/sources/{source}/site")) == [SCHEDULE, "index.html", "news.html"]
    assert (host.live["count"], host.live["next_change"], host.live["last_change"]) == (3, "2031-03-01T00:00:00Z", "2035-01-01T00:00:00Z")
    host.assert_healthy()


def test_titles_and_texts_are_in_no_answer_and_no_log(scheduled: EventsHost) -> None:
    scheduled.tick("2031-03-02T00:00:00Z")
    said = [scheduled.file("/var/log/vpn-bot-site.log").read_text(), json.dumps(scheduled.state()),
            scheduled.helper("status")[2], json.dumps(scheduled.journal())]
    assert not [t for t in (ALPHA, BETA, GAMMA, "Later words", "First words") if any(t in text for text in said)]


# ── the plan ─────────────────────────────────────────────────────────────────
def test_the_plan_tells_the_events_and_seals_them(host: EventsHost) -> None:
    rc, first = plan(host, site())
    assert rc == 0 and first["events"]["state"] == "on"
    assert {k: first["events"]["record"][k] for k in ("count", "next_change", "last_change", "rendered_at")} == {
        "count": 3, "next_change": "2031-03-01T00:00:00Z", "last_change": "2035-01-01T00:00:00Z", "rendered_at": host.now}
    assert GAMMA not in json.dumps(first)
    later = [*json.loads(schedule())["events"], news("delta", "2036-01-01T00:00Z", "Delta")]
    rc, second = plan(host, {**site(), SCHEDULE: schedule(later)}, 2)
    assert rc == 0 and second["new"]["tree"] == first["new"]["tree"] and second["sha256"] != first["sha256"]


def test_a_mistake_of_the_year_2035_stops_the_plan_of_2031(host: EventsHost) -> None:
    events = json.loads(schedule())["events"]
    events[2]["fields"] = {"link": "gone.html"}
    events[0]["fields"] = events[1]["fields"] = {"link": "news.html"}
    page = b'<!--ev:each limit="1"--><a href="{{link}}">x</a><!--ev:empty-->-<!--ev:end-->'
    rc, answer = plan(host, {**site(events), "index.html": page})
    assert rc == 3 and blocking(answer) == ["ev_dead_link"] and "gone.html" in answer["blocking"][0]


def test_the_warnings_of_the_check_and_of_a_copy_for_hysteria2(host: EventsHost) -> None:
    host.write("/etc/hysteria/config.yaml", "masquerade:\n  type: file\n  file:\n    dir: /var/www/copy\n")
    rc, answer = plan(host, site([news("soon", "2031-02-01T00:00Z", "Soon")]))
    codes = [c["msg"] for c in answer["warnings_msgs"]]
    assert rc == 0 and "ev_short" in codes and "events_hysteria2_own_copy" in codes


def test_an_event_between_plan_apply_and_verify_changes_nothing(host: EventsHost) -> None:
    host.now = "2031-02-28T23:59:59Z"
    rc, answer = plan(host, site())
    assert rc == 0
    host.now = "2031-03-01T00:00:01Z"       # Alpha is out: the tick waits for the plan
    assert host.tick()["did"] == "nothing"
    assert host.helper("apply", "--run", "1", "--expect-plan", answer["sha256"])[0] == 0
    assert host.tree() == shown()
    host.now = "2031-06-01T00:00:01Z"
    assert host.tick()["did"] == "nothing" and host.tree() == shown()
    assert host.helper("verify", "--run", "1")[0] == 0
    assert host.helper("commit", "--run", "1")[0] == 0
    assert host.tick()["did"] == "updated"
    assert host.tree() == shown(BETA, ALPHA)
    host.assert_healthy()


def test_the_same_archive_is_nothing_to_do_until_its_schedule_differs(scheduled: EventsHost) -> None:
    assert plan(scheduled, site(), 2)[1]["nothing_to_do"] is True
    longer = [*json.loads(schedule())["events"], news("delta", "2036-01-01T00:00Z", "Delta")]
    rc, result = scheduled.deploy(zip_bytes({**site(), SCHEDULE: schedule(longer)}), 3)
    assert rc == 0, result
    assert scheduled.live["count"] == 4 and scheduled.tree() == shown()
    scheduled.assert_healthy()


# ── the source moves with the tree ───────────────────────────────────────────
def test_an_ordinary_archive_turns_the_events_off_and_a_revert_on_again(scheduled: EventsHost) -> None:
    rc, answer = plan(scheduled, SITE_V2, 2)
    assert rc == 0 and answer["events"]["state"] == "off"
    assert scheduled.deploy(zip_bytes(SITE_V2), 2)[0] == 0
    assert scheduled.live == {} and len(scheduled.sources()) == 1
    assert scheduled.tick("2031-07-01T00:00:00Z")["why"] == "off" and scheduled.tree() == SITE_V2
    assert scheduled.revert(3)[0] == 0
    assert scheduled.tree() == shown(), "the version as it was kept"
    assert scheduled.tick("2031-07-01T00:00:00Z")["did"] == "updated"
    assert scheduled.tree() == shown(BETA, ALPHA), "and the next tick brings it to the present"
    scheduled.assert_healthy()


def test_a_revert_from_one_schedule_to_another(scheduled: EventsHost) -> None:
    other = site([news("other", "2031-02-01T00:00Z", "Other news")])
    assert scheduled.deploy(zip_bytes(other), 2)[0] == 0
    assert scheduled.tick("2031-06-02T00:00:00Z")["did"] == "updated" and scheduled.tree() == shown("Other news")
    assert scheduled.revert(3)[0] == 0
    scheduled.tick()
    assert scheduled.tree() == shown(BETA, ALPHA) and scheduled.live["count"] == 3
    scheduled.assert_healthy()


def test_the_replaced_version_keeps_when_it_was_deployed(scheduled: EventsHost) -> None:
    """A page the bot itself updated is not a hand edit: `deployed_at` and `archive` stay."""
    deployed = scheduled.state()["current"]
    scheduled.tick("2031-03-02T00:00:00Z")
    assert scheduled.deploy(zip_bytes(SITE_V2), 2)[0] == 0
    kept = scheduled.state()["releases"][-1]
    assert (kept["deployed_at"], kept["archive"], kept["source"]) == (deployed["deployed_at"], deployed["archive"], "upload")


def test_a_kept_version_whose_source_is_gone_comes_back_as_an_ordinary_one(scheduled: EventsHost) -> None:
    assert scheduled.deploy(zip_bytes(SITE_V2), 2)[0] == 0
    (source,) = scheduled.sources()
    scheduled.file(f"{STATE_DIR}/sources/{source}/site/{SCHEDULE}").write_bytes(b"{}")
    rc, answer, _ = scheduled.helper("plan", "revert", "--run", "3")
    assert rc == 0 and [c["msg"] for c in answer["warnings_msgs"]] == ["events_kept_source_gone"] and "events" not in answer
    assert scheduled.revert(4)[0] == 0
    assert scheduled.tree() == shown() and scheduled.live == {} and scheduled.sources() == []


def test_sources_go_with_the_versions_that_are_dropped(host: EventsHost) -> None:
    for run_id in range(1, 9):
        assert host.deploy(zip_bytes(site([news("n", f"2031-0{run_id}-10T00:00Z", f"News {run_id}")])), run_id)[0] == 0
    assert len(host.state()["releases"]) == 5 and len(host.sources()) == 6
    host.assert_healthy()


@pytest.mark.parametrize("exchange", [True, False], ids=["exchange", "two renames"])
@pytest.mark.parametrize("step", ["site_stage", "site_swap", "site_env", "verify", "commit", "killed"])
@pytest.mark.parametrize("action", ["deploy", "revert"])
def test_a_failure_anywhere_leaves_the_tree_and_its_source(scheduled: EventsHost, action: str, step: str, exchange: bool) -> None:
    host = scheduled
    seam = {} if exchange else {"VPN_BOT_SITE_SELFTEST_NO_EXCHANGE": "1"}
    if action == "revert":
        assert host.deploy(zip_bytes(site([news("o", "2031-02-01T00:00Z", "Other")], extra=b"<p>an extra page</p>")), 2)[0] == 0
        args = ("plan", "revert", "--run", "9")
    else:
        digest = host.upload(zip_bytes(site([news("n", "2031-02-01T00:00Z", "New")], extra=b"<p>an extra page</p>")))
        args = ("plan", "deploy", "--run", "9", "--digest", digest)
    before, env = host.everything(), host.env()
    rc, answer, _ = host.helper(*args)
    assert rc == 0, answer
    if step.startswith("site_"):
        seam["VPN_BOT_SITE_SELFTEST_FAIL"] = step
    rc, _, _ = host.helper("apply", "--run", "9", "--expect-plan", answer["sha256"], **seam)
    if step.startswith("site_"):
        assert rc == 6
    else:
        assert rc == 0 and host.tree() != before and len(host.sources()) == (3 if action == "revert" else 2)
        assert host.tick("2031-02-02T00:00:00Z")["did"] == "nothing", "an open journal: not a tick's time"
        if step == "commit":
            assert host.helper("commit", "--run", "9", VPN_BOT_SITE_SELFTEST_FAIL="commit", **seam)[0] == 1
        assert host.helper(*(("recover",) if step == "killed" else ("rollback", "--run", "9")), **seam)[0] == 0
    assert host.everything() == before and host.env() == env
    host.assert_healthy()
    assert host.tick("2031-06-02T00:00:00Z")["did"] == "updated", "and its events go on"
    host.assert_healthy()


# ── the ticks ────────────────────────────────────────────────────────────────
def test_a_tick_replaces_only_the_pages_that_differ(host: EventsHost) -> None:
    # The second page shows another kind: it does not change when Alpha is out.
    assert host.deploy(zip_bytes({**site(), "news.html": b'<!--ev:each kind="other"-->x<!--ev:empty-->-<!--ev:end-->'}))[0] == 0
    host.file(f"{DOCROOT}/index.html").chmod(0o640)
    before = {rel: (host.file(DOCROOT) / rel).stat() for rel in host.tree()}
    assert host.tick("2031-02-28T23:59:59Z") == {"ok": True, "did": "nothing", "why": "wait"}
    result = host.tick("2031-03-01T00:00:00Z")
    assert (result["did"], result["pages"], result["next_change"]) == ("updated", ["index.html"], "2031-06-01T00:00:00Z")
    after = {rel: (host.file(DOCROOT) / rel).stat() for rel in host.tree()}
    assert [rel for rel in before if before[rel].st_ino != after[rel].st_ino] == ["index.html"]
    assert after["index.html"].st_mode & 0o777 == 0o640
    assert host.pool() == ["/", "/about.html", "/news.html"]
    host.assert_healthy()


def test_a_tick_does_not_look_at_the_site_before_its_time(scheduled: EventsHost, monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*_: Any) -> None:
        raise AssertionError("an idle tick hashes, locks and logs nothing")

    for name in ("file_sha256", "scan_tree", "helper_lock", "discover", "run"):
        monkeypatch.setattr(SITE, name, never)
    monkeypatch.setattr(SITE.Ctx, "log", never)
    assert scheduled.tick("2031-02-01T00:00:00Z")["why"] == "wait"


def test_a_tick_waits_for_the_lock_the_journal_and_a_plan(scheduled: EventsHost) -> None:
    scheduled.now = "2031-03-02T00:00:00Z"
    before = scheduled.everything()
    ctx = SITE.Ctx(root=str(scheduled.root), bin_dir=str(scheduled.bin), fail_at="", no_exchange=False)
    # The wizard's lock too: a backup reads the site first and its state later, and an update in
    # between would give a copy whose pages are not the recorded ones.
    assert f'LOCK_PATH = "{SITE.WIZARD_LOCK}"' in (ROOT / "scripts/wizard/vpn-bot-wizard-lib").read_text(encoding="utf-8")
    for lock in (SITE.LOCK_FILE, SITE.WIZARD_LOCK):
        with SITE.helper_lock(ctx, lock):
            assert scheduled.tick()["why"] == "busy"
    rc, answer = plan(scheduled, SITE_V2, 2)
    assert rc == 0 and scheduled.tick()["why"] == "plan"
    assert scheduled.helper("apply", "--run", "2", "--expect-plan", answer["sha256"])[0] == 0
    assert scheduled.tick()["why"] == "journal"
    assert scheduled.helper("rollback", "--run", "2")[0] == 0
    assert scheduled.everything() == before
    assert scheduled.tick()["did"] == "updated"


def test_an_abandoned_plan_does_not_stop_the_updates(scheduled: EventsHost) -> None:
    scheduled.now = "2031-03-02T00:00:00Z"
    assert plan(scheduled, SITE_V2, 2)[0] == 0
    path = scheduled.file(f"{STATE_DIR}/work/2/plan.json")
    for age, did in ((PLAN_TTL.total_seconds(), "nothing"), (SITE.PLAN_WAIT + 1, "updated")):
        os.utime(path, (time.time() - age,) * 2)
        assert scheduled.tick()["did"] == did
    assert PLAN_TTL.total_seconds() < SITE.PLAN_WAIT <= PLAN_TTL.total_seconds() + 600
    # Whoever comes back to that plan finds that the site has changed since.
    saved = json.loads(path.read_text())
    rc, result, _ = scheduled.helper("apply", "--run", "2", "--expect-plan", saved["sha256"])
    assert (rc, result["error"]) == (3, "plan_changed")


def test_a_plan_dated_in_the_future_counts_as_abandoned(scheduled: EventsHost) -> None:
    assert plan(scheduled, SITE_V2, 2)[0] == 0
    os.utime(scheduled.file(f"{STATE_DIR}/work/2/plan.json"), (time.time() + 86400,) * 2)
    assert scheduled.tick("2031-03-02T00:00:00Z")["did"] == "updated"


def test_a_tick_cut_off_between_two_pages_is_finished_by_the_next(scheduled: EventsHost) -> None:
    scheduled.now = "2031-03-01T00:00:00Z"
    assert scheduled.helper("events-tick", VPN_BOT_SITE_SELFTEST_FAIL="events_page")[0] == 1
    half = scheduled.tree()
    assert half["index.html"] == shown(ALPHA)["index.html"] and half["news.html"] == shown()["news.html"]
    status = scheduled.helper("status")[1]
    assert status["current"]["modified"] is False and status["events"]["state"] == "on", "nobody's edit"
    assert scheduled.tick("2031-06-01T00:00:00Z")["pages"] == ["index.html", "news.html"]
    assert scheduled.tree() == shown(BETA, ALPHA)
    scheduled.assert_healthy()


def test_a_deploy_over_a_tick_that_was_cut_off(scheduled: EventsHost) -> None:
    deployed = scheduled.state()["current"]["deployed_at"]
    scheduled.now = "2031-03-01T00:00:00Z"
    assert scheduled.helper("events-tick", VPN_BOT_SITE_SELFTEST_FAIL="events_page")[0] == 1
    half = scheduled.tree()
    scheduled.put_tree(f"{DOCROOT.replace('decoy', '.decoy')}.vpn-bot-site-events", {"news.html": b"left by a kill -9"})
    assert scheduled.deploy(zip_bytes(SITE_V2), 2)[0] == 0
    assert scheduled.state()["releases"][-1]["deployed_at"] == deployed
    assert scheduled.revert(3)[0] == 0 and scheduled.tree() == half
    assert scheduled.tick()["did"] == "updated" and scheduled.tree() == shown(ALPHA)
    scheduled.assert_healthy()


def test_a_failure_of_the_disk_is_tried_again(scheduled: EventsHost, monkeypatch: pytest.MonkeyPatch) -> None:
    scheduled.now = "2031-03-01T00:00:00Z"
    real = SITE.replace_page

    def full(ctx: Any, made: Path, live: Path) -> None:
        if live.name == "news.html":
            raise OSError(28, "No space left on device", str(live))
        real(ctx, made, live)
    monkeypatch.setattr(SITE, "replace_page", full)
    assert scheduled.helper("events-tick")[0] == 5
    monkeypatch.setattr(SITE, "replace_page", real)
    assert scheduled.tick()["did"] == "updated" and scheduled.tree() == shown(ALPHA)
    scheduled.assert_healthy()


def test_a_clock_far_behind_changes_nothing(scheduled: EventsHost) -> None:
    scheduled.tick("2031-03-01T00:00:00Z")
    before = scheduled.everything()
    scheduled.now = "2031-02-28T22:59:00Z"
    rc, result, _ = scheduled.helper("events-tick")
    assert rc == 3 and blocking(result) == ["events_paused_clock"]
    assert scheduled.everything() == before
    assert scheduled.helper("status")[1]["events"]["paused"]["code"] == "clock"
    scheduled.now = "2031-02-28T23:30:00Z"
    assert scheduled.tick()["did"] == "nothing", "half an hour is no reason to worry"


# ── the pause ────────────────────────────────────────────────────────────────
def _edit(host: EventsHost) -> None:
    host.file(f"{DOCROOT}/news.html").write_text("<h1>edited by hand</h1>")


def _remove(host: EventsHost) -> None:
    host.file(f"{DOCROOT}/news.html").unlink()


def _link_page(host: EventsHost) -> None:
    _remove(host)
    victim = host.write("/etc/victim", "not the site's")
    host.file(f"{DOCROOT}/news.html").symlink_to(victim)


def _by_hand(host: EventsHost) -> None:
    for path in sorted(host.file(DOCROOT).rglob("*"), reverse=True):
        path.rmdir() if path.is_dir() else path.unlink()
    host.put_tree(DOCROOT, {"index.html": b"another site"})


@pytest.mark.parametrize(("change", "code", "page"), [
    pytest.param(_edit, "changed", "news.html", id="edited"),
    pytest.param(_remove, "missing", "news.html", id="gone"),
    pytest.param(_link_page, "symlink", "news.html", id="a link"),
    pytest.param(_by_hand, "changed", "index.html", id="another site"),
])
def test_a_page_that_is_not_the_bots_pauses_the_schedule(scheduled: EventsHost, change: Any, code: str, page: str) -> None:
    change(scheduled)
    before = scheduled.tree()
    result = scheduled.tick("2031-03-01T00:00:00Z")
    assert result["did"] == "paused" and result["paused"]["code"] == code
    assert scheduled.tree() == before, "not a byte of a page is written, the other pages included"
    assert {k: scheduled.live["paused"][k] for k in ("code", "page", "at")} == {"code": code, "page": page, "at": "2031-03-01T00:00:00Z"}
    state = scheduled.state()
    assert scheduled.tick("2031-06-01T00:00:00Z") == {"ok": True, "did": "nothing", "why": "paused"}
    assert scheduled.tree() == before and scheduled.state() == state
    status = scheduled.helper("status")[1]["events"]
    assert status["state"] == "paused" and status["paused"]["msg"] == f"events_paused_{code}"
    if code == "symlink":
        assert scheduled.file("/etc/victim").read_text() == "not the site's"


def test_an_edit_during_the_render_is_seen_before_the_first_write(scheduled: EventsHost, monkeypatch: pytest.MonkeyPatch) -> None:
    real = SITE.events_helper

    def slow(ctx: Any, *args: str) -> Any:
        answer = real(ctx, *args)
        _edit(scheduled)
        return answer
    monkeypatch.setattr(SITE, "events_helper", slow)
    assert scheduled.tick("2031-03-01T00:00:00Z")["did"] == "paused"
    assert scheduled.tree() == {**shown(), "news.html": b"<h1>edited by hand</h1>"}


def test_a_site_nginx_serves_from_elsewhere_now(scheduled: EventsHost) -> None:
    conf = scheduled.file("/etc/nginx/conf.d/decoy.conf")
    conf.write_text(conf.read_text().replace(DOCROOT, "/var/www/other"))
    scheduled.put_tree("/var/www/other", shown())
    assert scheduled.tick("2031-03-01T00:00:00Z")["paused"]["code"] == "moved"
    assert scheduled.tree("/var/www/other") == shown() == scheduled.tree()


def test_a_damaged_source_pauses(scheduled: EventsHost) -> None:
    (source,) = scheduled.sources()
    scheduled.file(f"{STATE_DIR}/sources/{source}/site/{SCHEDULE}").write_bytes(schedule([]))
    assert scheduled.tick("2031-03-01T00:00:00Z")["paused"]["code"] == "source"
    assert scheduled.tree() == shown()
    rc, answer = scheduled.resume(2)
    assert rc == 3 and blocking(answer) == ["events_nothing_to_resume"]


def test_an_edit_of_a_page_without_marks_is_kept_and_seen(scheduled: EventsHost) -> None:
    scheduled.file(f"{DOCROOT}/about.html").write_text("edited")
    assert scheduled.tick("2031-03-01T00:00:00Z")["did"] == "updated"
    assert scheduled.tree() == {**shown(ALPHA), "about.html": b"edited"}
    assert scheduled.helper("status")[1]["current"]["modified"] is True, "the 🟡 is about the hand edit"


def test_resume_puts_the_pages_back_and_ends_the_pause(scheduled: EventsHost) -> None:
    _edit(scheduled)
    scheduled.file(f"{DOCROOT}/about.html").write_text('<a href="index.html">an edit that stays</a>')
    scheduled.tick("2031-03-01T00:00:00Z")
    edited = scheduled.tree()
    rc, answer = scheduled.resume(2)
    assert rc == 0, answer
    assert answer["diff"]["changed"] == ["index.html", "news.html"] and answer["events"]["state"] == "on"
    assert scheduled.tree() == {**shown(ALPHA), "about.html": edited["about.html"]}
    assert scheduled.live["paused"] is None and scheduled.tick("2031-06-01T00:00:00Z")["did"] == "updated"
    scheduled.assert_healthy()
    assert scheduled.revert(3)[0] == 0
    assert scheduled.tree() == edited, "the edited version is kept, like any replaced one"
    assert scheduled.helper("status")[1]["events"]["state"] == "paused", "and so is its pause"


def test_resume_when_only_the_state_is_paused(scheduled: EventsHost) -> None:
    """The edit was undone by hand: the trees are the same, and still there is something to do."""
    body = scheduled.tree()["news.html"]
    _edit(scheduled)
    scheduled.tick("2031-03-01T00:00:00Z")
    scheduled.file(f"{DOCROOT}/news.html").write_bytes(body)
    scheduled.now = "2031-02-28T23:59:00Z"
    assert scheduled.resume(2)[0] == 0
    assert scheduled.live["paused"] is None and scheduled.tick("2031-03-01T00:00:00Z")["did"] == "updated"


def test_resume_of_a_healthy_schedule_is_nothing_to_do(scheduled: EventsHost, tmp_path: Path) -> None:
    rc, answer, _ = scheduled.helper("plan", "resume", "--run", "2")
    assert rc == 0 and answer["nothing_to_do"] is True
    plain = EventsHost(tmp_path / "plain")
    rc, answer, _ = plain.helper("plan", "resume", "--run", "2")
    assert rc == 3 and blocking(answer) == ["events_nothing_to_resume"]


# ── ten years ────────────────────────────────────────────────────────────────
def test_ten_years_of_ticks_equal_a_fresh_build_at_every_moment(tmp_path: Path) -> None:
    host = EventsHost(tmp_path, pool="")
    host.now = "2026-12-30T00:00:00Z"
    files = {str(p.relative_to(TEMPLATE)): p.read_bytes() for p in TEMPLATE.rglob("*") if p.is_file()}
    assert host.deploy(zip_bytes(files))[0] == 0
    loaded = EV.load_site(TEMPLATE)
    first_seen: dict[str, str] = {}
    for event in loaded.schedule.events:
        first_seen[event.title] = min(first_seen.get(event.title, "9999"), str(EV.iso(event.announce)))
    updated = 0
    for at in years(EV, TEMPLATE, host.now):
        updated += host.tick(at)["did"] == "updated"
        live = host.tree()
        fresh = EV.render_all(loaded, EV.parse_time(at, "at"))
        assert {rel: live[rel] for rel in fresh} == fresh, at
        text = text_of(live)
        assert not [title for title, first in first_seen.items() if first > at and title in text], at
    assert updated > 100
    host.assert_healthy()


# ── the wizard ───────────────────────────────────────────────────────────────
def test_the_wizard_deploys_and_resumes_with_real_processes(host: EventsHost) -> None:
    digest = host.upload(zip_bytes(site()))
    assert host.wizard(1, "plan", action="deploy", digest=digest).returncode == 0
    text = next(e["text"] for e in host.events(1) if e["event"] == "plan")
    assert "Events of the site: 3 · next change 2031-03-01T00:00:00Z · last change 2035-01-01T00:00:00Z" in text
    assert GAMMA not in text and "ev:" not in text
    assert host.wizard(1, "execute", action="deploy", digest=digest).returncode == 0
    assert host.outcome(1) == "succeeded" and host.tree() == shown()
    _edit(host)
    host.tick("2031-03-01T00:00:00Z")
    assert host.wizard(2, "plan", action="resume").returncode == 0
    text = next(e["text"] for e in host.events(2) if e["event"] == "plan")
    assert text.startswith(f"take up the events again → {DOCROOT}") and "~ news.html" in text
    assert host.wizard(2, "execute", action="resume").returncode == 0
    assert host.tree() == shown(ALPHA) and host.live["paused"] is None


# ── the units ────────────────────────────────────────────────────────────────
def test_the_timer_is_cheap_and_quiet() -> None:
    units = ROOT / "deploy" / "host" / "systemd"
    service = (units / "vpn-bot-site-events.service").read_text(encoding="utf-8")
    timer = (units / "vpn-bot-site-events.timer").read_text(encoding="utf-8")
    assert "Type=oneshot\n" in service and f"ExecStart={SITE_HELPER} events-tick --json\n" in service
    assert "vpn-bot.service" not in service, "it works without the bot"
    assert "[Install]" not in service, "the timer alone starts it"
    assert "LogLevelMax=notice" in service and "MemoryMax=256M" in service
    assert "OnCalendar=*:0/5\n" in timer and "WantedBy=timers.target" in timer


def test_a_full_backup_has_the_schedule() -> None:
    snapshot = load(ROOT / "scripts" / "wizard" / "vpn-bot-wizard-snapshot", "vpn_bot_wizard_snapshot_for_events_tests")
    entry = next(e for e in snapshot.REGISTRY if e.key == "site_state")
    assert not snapshot.excluded(entry, f"sources/20310101T000000Z-0123456789ab/site/{SCHEDULE}")
    assert snapshot.excluded(entry, "releases/x/index.html")


# ── the texts ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(("events", "page", "expected"), [
    pytest.param([news("a", "2031-02-30T00:00Z", "T")], None, "событие a, start: такой даты или времени нет: '2031-02-30T00:00Z'", id="schedule"),
    pytest.param(None, b"<!--ev:each-->{{link}}<!--ev:empty--><!--ev:end-->",
                 "событие alpha, страница index.html, строка 1: у события нет значения для link", id="page and event"),
    pytest.param(None, b"<!--ev:each-->{{start|%Q}}<!--ev:empty--><!--ev:end-->",
                 "событие alpha, страница index.html, строка 1: формат времени '%Q' не поддерживается, есть %B %b %A %a %-d %Y %m %d %H %M %%", id="nested"),
])
def test_a_refusal_reaches_the_screen_in_russian(host: EventsHost, events: Any, page: bytes | None, expected: str) -> None:
    """The plan of the wizard is lines without codes: the bot knows them by their templates."""
    rc, answer = plan(host, {**site(events), **({"index.html": page} if page else {})})
    assert rc == 3
    with use_locale("ru"):
        assert say(answer["blocking"][0]) == expected
