"""The geo files the bot gives (services/geo_admin.py): taken from a GitHub on the loopback, built,
followed by every change of the rules, and never replaced by something worse.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from geo_fakes import NEW, NEXT, OLD, SITES, Releases, originals
from test_key_bundle_reconcile import ADMIN, OWNER, _Users
from test_key_templates import _TplEstate, estate  # noqa: F401 (the fixture)

from adapters.clock import ClockProvider
from adapters.geo_source import GeoSource
from repositories.routing_profiles import RoutingRepository
from services import geo_admin as ga
from services import routing_profiles as rp
from services.errors import AccessDenied, ServiceError
from services.geo_files import GEOIP, GEOSITE, categories
from services.geo_serving import ORIGINALS, SERVED, read_serving
from services.key_bundle_views import KeyBundleViewService
from services.routing_admin import RoutingService
from services.vpn_keys import VpnKeyQueryService

WEDNESDAY = 1_765_335_600  # 2025-12-10 03:00 UTC


class _World:
    def __init__(self, estate: _TplEstate, root: Path, releases: Releases, url: str) -> None:  # noqa: F811
        users: Any = _Users()
        self.now = float(WEDNESDAY)
        self.root, self.releases, self.estate = root, releases, estate
        self.settings = replace(estate.settings, hysteria2_sni="sub.example.net", subscription_public_port=8443)
        repo = RoutingRepository(estate.db)
        self.geo = ga.GeoService(
            store=estate.db, routing=repo, templates=estate.templates, users=users, audit=estate.audit, settings=self.settings,
            source=GeoSource(url), root=root, clock=lambda: self.now, downloads_file=root / "none.json")
        views = KeyBundleViewService(bundles=estate.service.bundles, users=users, settings=self.settings, audit=estate.audit)
        self.routing = RoutingService(
            repo=repo, templates=estate.templates, bundles=estate.service.bundles, users=users, audit=estate.audit,
            clock=ClockProvider(), bundle_for=views.get_for_actor, key_for=VpnKeyQueryService(vpn_keys=estate.vpn_keys, users=users).get_for_actor,
            in_bundle=estate.vpn_keys.is_bundle_member, geo=self.geo)

    def listed(self, kind: str) -> set[str]:
        serving = read_serving(self.root)
        assert serving is not None
        path = self.root / SERVED / serving.files[kind].name
        assert set(categories(path)) == set(serving.files[kind].categories), "the file has what the note says"
        return set(serving.files[kind].categories)

    async def rules(self, **lists: list[str]) -> None:
        profile = await self.routing.repo.get(1)
        assert profile is not None
        await self.routing.save(ADMIN, 1, rp.changed(profile.data, **lists), expected=rp.version(profile.data))

    def on_disk(self) -> set[str]:
        return {path.name for path in (self.root / ORIGINALS).iterdir()}


@pytest_asyncio.fixture
async def world(estate: _TplEstate, tmp_path: Path) -> AsyncIterator[_World]:  # noqa: F811
    releases = Releases()
    url = await releases.start()
    try:
        yield _World(estate, tmp_path / "geo", releases, url)
    finally:
        await releases.stop()


async def _refused(work: Any, key: str) -> dict[str, Any]:
    with pytest.raises(ServiceError) as caught:
        await work
    assert caught.value.key == key
    return dict(caught.value.params or {})


# ── taking and giving ────────────────────────────────────────────────────────


async def test_switched_on_it_gives_only_what_the_rules_name(world: _World) -> None:
    steps: list[tuple[str, str]] = []

    async def on_progress(step: str, state: str, percent: int | None) -> None:
        if (step, state) not in steps:
            steps.append((step, state))

    assert await world.geo.serving() is None
    report = await world.geo.update(ADMIN, switch_on=True, on_progress=on_progress)
    assert (report.new, report.tag) == (True, OLD)
    assert steps == [("find", "run"), ("find", "ok"), ("download", "run"), ("download", "ok"), ("build", "run"), ("build", "ok")]
    assert world.listed(GEOSITE) == {"category-ru", "private", "category-ntp"} and world.listed(GEOIP) == {"ru", "private"}
    ours = await world.geo.dress(rp.STARTER)
    assert ours["Geositeurl"] == f"https://sub.example.net:8443/geo/{report.serving.secret}/geosite.dat"
    assert len(report.serving.secret) >= 22 and ours["LastUpdated"] == str(WEDNESDAY)
    # Asked again: nothing new, nothing downloaded, and an app has no reason to load anything again.
    asked = len(world.releases.asked)
    world.now += 100
    again = await world.geo.update(ADMIN)
    assert (again.new, len(world.releases.asked)) == (False, asked) and again.serving.changed_at == WEDNESDAY


async def test_before_the_switch_the_profiles_stay_as_they_are(world: _World) -> None:
    await world.geo.update(ADMIN)
    assert await world.geo.dress(rp.STARTER) == rp.STARTER


async def test_only_a_superadmin(world: _World) -> None:
    for work in (world.geo.update(OWNER), world.geo.overview(OWNER), world.geo.rollback(OWNER, OLD), world.geo.switch_off(OWNER),
                 world.geo.set_schedule(OWNER, "day", 1, 1), world.geo.lookup(OWNER, "example.com"), world.geo.check(OWNER),
                 world.geo.delete_own(OWNER, "my-x", expected=""), world.geo.draft_own(OWNER, "my-x", "example.com")):
        with pytest.raises(AccessDenied):
            await work
    assert world.releases.asked == []


@pytest.mark.parametrize(("spoil", "key"), [
    pytest.param(lambda r: setattr(r, "down", True), "geo_err_source_answer", id="github_answers_nothing"),
    pytest.param(lambda r: r.digests.update({"geoip.dat": "0" * 64}), "geo_err_source_digest", id="another_sha256"),
    pytest.param(lambda r: r.files[NEW].pop("geosite.dat"), "geo_err_source_answer", id="a_file_is_missing"),
    pytest.param(lambda r: r.files[NEW].update({"geoip.dat": b"not a geo file"}), "geo_err_original", id="another_format"),
    pytest.param(lambda r: r.files.update({NEW: originals({c: v for c, v in SITES.items() if c != "category-ru"})}),
                 "geo_err_vanished", id="a_category_is_gone"),
])
async def test_whatever_fails_the_old_build_stays(world: _World, spoil: Any, key: str) -> None:
    before = (await world.geo.update(ADMIN, switch_on=True)).serving
    world.releases.files[NEW] = originals(SITES | {"private": ["domain:new"]})
    world.releases.latest = NEW
    spoil(world.releases)
    params = await _refused(world.geo.update(ADMIN), key)
    if key == "geo_err_vanished":
        assert params == {"names": "geosite:category-ru", "version": NEW}
    assert await world.geo.serving() == before
    assert (await world.geo.state()).current == OLD
    world.releases.down = False
    world.releases.digests.clear()
    world.releases.files[NEW] = originals(SITES | {"private": ["domain:new"]})
    if key not in ("geo_err_original", "geo_err_vanished"):  # those files are on the disk already, checked by their sha256
        assert (await world.geo.update(ADMIN)).tag == NEW


async def test_back_to_the_release_before(world: _World) -> None:
    first = (await world.geo.update(ADMIN, switch_on=True)).serving
    world.releases.files[NEW] = originals(SITES | {"private": ["domain:new"]})
    world.releases.latest, world.now = NEW, world.now + 50
    second = (await world.geo.update(ADMIN)).serving
    assert second.changed_at == world.now and world.on_disk() == {OLD, NEW}
    assert (await world.geo.overview(ADMIN)).can_go_back
    await _refused(world.geo.rollback(ADMIN, NEW), "geo_err_no_previous")
    back = (await world.geo.rollback(ADMIN, OLD)).serving
    assert back.files == first.files and back.changed_at > second.changed_at, "an app has to load the old ones again"
    # The schedule does not take the same release again; the admin's own press does, without a download.
    assert not (await world.geo.update(None)).new
    asked = len(world.releases.asked)
    assert (await world.geo.update(ADMIN)).tag == NEW and len(world.releases.asked) == asked
    # A newer one goes over the skipped one, and only two stay.
    await world.geo.rollback(ADMIN, OLD)
    world.releases.files[NEXT] = originals()
    world.releases.latest = NEXT
    assert (await world.geo.update(None)).tag == NEXT and world.on_disk() == {OLD, NEXT}


# ── following the rules ──────────────────────────────────────────────────────


async def test_a_change_of_the_rules_is_built_at_once(world: _World) -> None:
    await world.geo.update(ADMIN, switch_on=True)
    await world.rules(BlockSites=["geosite:ads"], DirectIp=["geoip:ru"])
    assert world.listed(GEOSITE) == {"category-ru", "private", "category-ntp", "ads"}
    # An app that did not update its rules yet still needs what they named.
    await world.rules(BlockSites=[], DirectSites=["geosite:category-ru"])
    assert "ads" in world.listed(GEOSITE)
    world.now += ga.RECENT_SECONDS + 1
    await world.geo.follow()
    assert world.listed(GEOSITE) == {"category-ru", "private"} and world.listed(GEOIP) == {"ru", "private"}


async def test_a_category_that_is_nowhere_is_refused_at_the_save(world: _World) -> None:
    await world.rules(DirectSites=["geosite:not-known-yet"])  # no originals: nothing to look it up in
    await world.geo.update(ADMIN, switch_on=True)
    overview = await world.geo.overview(ADMIN)
    assert [(name, error.key) for name, error in overview.problems] == [("RU без VPN", "geo_err_category")]
    assert (await world.geo.dress({**rp.STARTER, "DirectSites": ["geosite:not-known-yet"]}))["Geoipurl"] == rp.STARTER["Geoipurl"]
    await world.rules(DirectSites=["geosite:Category-RU"])
    draft = await world.routing.draft(ADMIN, 1, rp.changed(rp.STARTER, DirectSites=["geosite:categori-ru"], DirectIp=["geoip:!xx"]))
    assert [p.error.params for p in draft.problems] == [
        {"name": "geosite:categori-ru", "version": OLD}, {"name": "geoip:xx", "version": OLD}]
    with pytest.raises(ServiceError):
        await world.rules(DirectSites=["geosite:categori-ru"])


async def test_an_own_category_lives_through_an_update_and_goes_only_unused(world: _World) -> None:
    geo = world.geo
    new, old, problems = await geo.draft_own(ADMIN, "my-direct", "# mine\nexample.com\nfull:www.example.org # one\n203.0.113.0/24\nexample.com")
    assert (new.sites, new.ips, old, problems) == (("domain:example.com", "full:www.example.org"), ("203.0.113.0/24",), None, ())
    await geo.save_own(ADMIN, new, expected="")
    await _refused(geo.save_own(ADMIN, new, expected=""), "geo_err_own_stale")
    draft = await world.routing.draft(ADMIN, 1, rp.changed(rp.STARTER, DirectSites=["geosite:my-direct"]))
    assert [p.error.key for p in draft.problems] == ["geo_err_own_off"], "GitHub's files do not have it"
    await geo.update(ADMIN, switch_on=True)
    assert "my-direct" not in world.listed(GEOSITE), "nobody needs it yet"
    await world.rules(DirectSites=["geosite:category-ru", "geosite:my-direct"], DirectIp=["geoip:my-direct"])
    assert "my-direct" in world.listed(GEOSITE) and "my-direct" in world.listed(GEOIP)
    world.releases.files[NEW], world.releases.latest = originals(), NEW
    await geo.update(ADMIN)
    assert "my-direct" in world.listed(GEOSITE)
    params = await _refused(geo.delete_own(ADMIN, "my-direct", expected=new.version), "geo_err_own_in_rules")
    assert params["profiles"] == "RU без VPN"
    _, _, problems = await geo.draft_own(ADMIN, "my-direct", "example.com")
    assert [p.error.key for p in problems] == ["geo_err_own_in_rules"], "its addresses are in the rules"
    await _refused(geo.switch_off(ADMIN), "geo_err_own_used")
    await world.rules(DirectSites=["geosite:category-ru"], DirectIp=["geoip:ru"])
    await geo.delete_own(ADMIN, "my-direct", expected=new.version)
    assert await geo.own() == {} and "my-direct" not in world.listed(GEOSITE)


def test_every_line_that_is_wrong_is_named() -> None:
    _, problems = ga.parse_own("my-x", "example.com\ngeosite:ru\nno such thing\n\n300.1.1.1")
    assert [(p.line, p.error.key) for p in problems] == [(2, "geo_err_own_nested"), (3, "rt_err_entry"), (5, "rt_err_entry")]
    assert [p.error.key for p in ga.parse_own("my-x", "# nothing")[1]] == ["geo_err_own_empty"]
    assert [p.error.key for p in ga.parse_own("my-x", "\n".join(f"a{i}.example.com" for i in range(ga.OWN_ENTRIES_MAX + 1)))[1]] == ["geo_err_own_many"]


@pytest.mark.parametrize(("text", "name"), [("direct", "my-direct"), ("geosite:MY-direct", "my-direct"), ("a b", None), ("", None), ("x" * 40, None)])
def test_an_own_name_cannot_be_one_of_the_originals(text: str, name: str | None) -> None:
    if name is None:
        with pytest.raises(ServiceError):
            ga.read_own_name(text)
    else:
        assert ga.read_own_name(text) == name


# ── one at a time, off, again ────────────────────────────────────────────────


async def test_a_second_change_is_refused_and_the_rules_are_not_lost(world: _World) -> None:
    await world.geo.update(ADMIN, switch_on=True)
    world.releases.files[NEW], world.releases.latest = originals(), NEW
    reached, go = asyncio.Event(), asyncio.Event()

    async def on_progress(step: str, state: str, percent: int | None) -> None:
        if (step, state) == ("build", "ok"):
            reached.set()
            await go.wait()

    running = asyncio.create_task(world.geo.update(ADMIN, on_progress=on_progress))
    await reached.wait()
    assert (await world.geo.overview(ADMIN)).busy
    await _refused(world.geo.update(ADMIN), "geo_err_busy")
    await _refused(world.geo.switch_off(ADMIN), "geo_err_busy")
    await world.rules(BlockSites=["geosite:ads"])  # saved while the files are being built
    go.set()
    await running
    assert "ads" in world.listed(GEOSITE)


async def test_an_update_cut_off_begins_again(world: _World) -> None:
    """The bot stops in the middle of a download: nothing is switched, the next one takes it whole."""
    async def stop(step: str, state: str, percent: int | None) -> None:
        if step == "download" and percent:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await world.geo.update(ADMIN, switch_on=True, on_progress=stop)
    assert await world.geo.serving() is None and not (await world.geo.state()).on
    assert (await world.geo.update(ADMIN, switch_on=True)).new and world.on_disk() == {OLD}


async def test_switched_off_the_files_stay_for_the_apps_that_have_the_address(world: _World) -> None:
    on = (await world.geo.update(ADMIN, switch_on=True)).serving
    world.now += 10
    await world.geo.switch_off(ADMIN)
    off = await world.geo.serving()
    assert off is not None and (off.on, off.secret, off.files) == (False, on.secret, on.files)
    data = await world.geo.dress(rp.STARTER)
    assert data["Geoipurl"] == rp.STARTER["Geoipurl"] and data["LastUpdated"] == str(int(world.now)), "GitHub's are loaded again"


async def test_no_room_or_no_right_is_said(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ga.shutil, "disk_usage", lambda path: SimpleNamespace(free=1024 * 1024))
    assert await _refused(world.geo.update(ADMIN), "geo_err_space") == {"free": 1, "need": 200}
    monkeypatch.undo()
    world.geo.root = world.root / "none" / "deep"
    await _refused(world.geo.update(ADMIN), "geo_err_root")
    world.geo.settings = replace(world.settings, subscription_public_port=0)
    await _refused(world.geo.update(ADMIN, switch_on=True), "geo_err_port")


# ── the schedule ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("every", "hour", "weekday", "last"), [
    ("day", 2, 0, WEDNESDAY - 3600), ("day", 3, 0, WEDNESDAY), ("day", 4, 0, WEDNESDAY - 23 * 3600),
    ("week", 2, 2, WEDNESDAY - 3600), ("week", 4, 2, WEDNESDAY + 3600 - 7 * 86400), ("week", 2, 3, WEDNESDAY - 3600 - 6 * 86400),
])
def test_the_scheduled_moments(every: str, hour: int, weekday: int, last: int) -> None:
    state = ga.GeoState(every=every, hour=hour, weekday=weekday)
    assert ga.last_moment(state, WEDNESDAY) == last
    assert ga.next_moment(state, WEDNESDAY) == last + (86400 if every == "day" else 7 * 86400)


async def test_the_schedule_runs_once_a_moment_and_reports_only_a_failure(world: _World) -> None:
    geo, told = world.geo, []

    async def notify(error: ServiceError) -> None:
        told.append(error.key)

    geo.notify = notify
    assert not await geo.due(), "off"
    await geo.update(ADMIN, switch_on=True)
    await geo.set_schedule(ADMIN, "day", 4, 0)
    assert not await geo.due(), "not at once"
    world.now += 3600
    assert await geo.due()
    await geo.run_scheduled()
    assert not await geo.due() and told == []
    # GitHub is away: three tries an hour apart, then a word to the admins and the next day.
    world.now += 86400
    world.releases.down = True
    for attempt in range(ga.TRIES):
        assert await geo.due(), attempt
        await geo.run_scheduled()
        assert not await geo.due()
        world.now += ga.RETRY_SECONDS
    assert told == ["geo_err_source_answer"] and (await geo.state()).error == "geo_err_source_answer"
    assert not await geo.due()
    world.now += 86400
    world.releases.down = False
    assert await geo.due()
    await geo.run_scheduled()
    assert (await geo.state()).error == "" and len(told) == 1
    await geo.set_schedule(ADMIN, "off", 4, 0)
    world.now += 7 * 86400
    assert not await geo.due()


async def test_a_database_from_another_server_fetches_the_files_anew(world: _World) -> None:
    await world.geo.update(ADMIN, switch_on=True)
    secret = (await world.geo.state()).secret
    moved = world.root.parent / "elsewhere"
    moved.mkdir()
    world.geo.root = world.root = moved
    assert (await world.geo.dress(rp.STARTER))["Geoipurl"] == rp.STARTER["Geoipurl"]
    assert await world.geo.due()
    await world.geo.run_scheduled()
    serving = await world.geo.serving()
    assert serving is not None and serving.on and serving.secret == secret and not await world.geo.due()


# ── looking ──────────────────────────────────────────────────────────────────


async def test_where_a_site_goes(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    await world.geo.update(ADMIN, switch_on=True)

    async def resolve(name: str) -> list[Any]:
        return [ga.ipaddress.ip_address("192.0.2.9")] if name == "shop.example.de" else []

    monkeypatch.setattr(ga, "_resolve", resolve)
    _, verdict = await world.geo.lookup(ADMIN, "https://www.example.ru/path?q=1")
    assert (verdict.target, verdict.taken, verdict.categories) == (
        "www.example.ru", ga.Taken("direct", "geosite:category-ru"), ("geosite:category-ru",))
    _, verdict = await world.geo.lookup(ADMIN, "shop.example.de")
    assert (verdict.taken, verdict.address) == (ga.Taken("direct", "geoip:ru"), "192.0.2.9")
    _, verdict = await world.geo.lookup(ADMIN, "example.com")
    assert verdict.taken == ga.Taken("proxy")
    _, verdict = await world.geo.lookup(ADMIN, "198.51.100.7")
    assert (verdict.taken, verdict.categories) == (ga.Taken("proxy"), ("geoip:de",))
    await _refused(world.geo.lookup(ADMIN, "not a site"), "geo_err_target")
