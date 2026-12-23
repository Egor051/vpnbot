"""«⬆️ Xray / Hysteria2» in the bot: GitHub's releases, any version, the kept binaries, the settings and
the new-version notice (adapters/github_releases.py, services/core_update.py, bot/handlers/admin_rotation.py).

No network: GitHub answers through a fake transport.

* The list, not /releases/latest: Xray marks fresh versions prerelease, so the latest STABLE is the
  highest stable tag of the list, and a prerelease is shown only when it is newer than that.
* Drafts and foreign tags are never offered; a rate limit, an HTTP error, a dead network are a
  message on the screen.
* Any version goes to the helper's plan with ``version=<tag>``; a tag of the other core is refused.
* The binaries the host kept (the helper's 0644 index) are listed without the installed one.
* The settings are SUPERADMIN-only and audited; the notice is off by default, told once per version.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_admin_fallback_ui import FakeCallback, _callbacks
from test_admin_rotation_ui import Shell, Totp, UiWizard, _fsm
from test_relay import ADMIN
from test_rotation_bot import Users, audit

from adapters.github_releases import GithubError, GithubReleases, Reply, parse_releases
from bot.handlers import admin_rotation
from db.database import Database
from i18n import t
from models.dto import TelegramUserProfile
from models.enums import UserRole
from repositories.users import UserRepository
from services.core_update import CACHE_MAX, CACHE_SECONDS, NOTICE_EVERY_SECONDS, CoreUpdateError, CoreUpdateService

SHA_A = "a" * 64
SHA_B = "b" * 64


def rel(tag: str, *, pre: bool = False, draft: bool = False, day: str = "2026-12-01") -> dict[str, Any]:
    return {"tag_name": tag, "prerelease": pre, "draft": draft, "published_at": f"{day}T10:00:00Z",
            "html_url": f"https://github.com/XTLS/Xray-core/releases/tag/{tag}"}


class GitHub:
    """GitHub's API, page by page: ``pages[(repo, page)]`` = the list; ``down`` = a dead network."""

    def __init__(self) -> None:
        self.pages: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.calls: list[tuple[str, int]] = []
        self.status = 200
        self.headers: dict[str, str] = {}
        self.down = False

    async def __call__(self, url: str, params: Mapping[str, str]) -> Reply:
        assert url.startswith("https://api.github.com/repos/") and url.endswith("/releases")
        repo = url.removeprefix("https://api.github.com/repos/").removesuffix("/releases")
        page = int(params["page"])
        self.calls.append((repo, page))
        if self.down:
            raise GithubError("GitHub: ClientConnectorError: Cannot connect to host api.github.com:443")
        if self.status != 200:
            return Reply(status=self.status, body={"message": "API rate limit exceeded for 203.0.113.7."}, headers=self.headers)
        return Reply(status=200, body=self.pages.get((repo, page), []), headers={})


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class Sent:
    def __init__(self) -> None:
        self.told: list[tuple[str, str]] = []
        self.fail = False

    async def __call__(self, component: str, tag: str) -> None:
        if self.fail:
            raise RuntimeError("Telegram is down")
        self.told.append((component, tag))


@pytest.fixture(autouse=True)
def _private_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    async def yes(*_: Any) -> bool:
        return True

    monkeypatch.setattr(admin_rotation, "ensure_private_callback", yes)


@pytest.fixture
async def world(tmp_path: Path) -> Any:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    await UserRepository(db).upsert_profile(TelegramUserProfile(ADMIN, "admin", "A"), UserRole.SUPERADMIN, "2026-12-01T00:00:00")
    xray, hy2 = tmp_path / "xray", tmp_path / "hysteria"
    xray.write_text("x")
    hy2.write_text("h")
    github = GitHub()
    clock = Clock()
    wizard = UiWizard()
    index = tmp_path / "core-archive.json"
    service = CoreUpdateService(store=db, shell=Shell(), users=Users(), audit=audit(db), wizard=wizard,  # type: ignore[arg-type]
                                binaries={"xray": xray, "hysteria2": hy2}, releases=GithubReleases(github),
                                archive_index=index, clock=clock)
    sent = Sent()
    service.notify = sent
    totp = Totp()
    services = SimpleNamespace(core_update=service, wizard=wizard, totp=totp, users=Users())
    try:
        yield SimpleNamespace(db=db, github=github, clock=clock, wizard=wizard, service=service, index=index, sent=sent,
                              services=services, totp=totp)
    finally:
        await db.close()


XRAY = "XTLS/Xray-core"
HY2 = "apernet/hysteria"


# ── the adapter ───────────────────────────────────────────────────────────────


def test_drafts_and_foreign_tags_are_never_offered() -> None:
    body = [rel("v26.2.0", pre=True), rel("v26.1.1", draft=True), rel("v26.1.0"), rel("nightly"), rel("v26.0.0-rc1"),
            "junk", {"tag_name": 5}]
    got = parse_releases("xray", body)
    assert [(r.tag, r.prerelease, r.published) for r in got] == [("v26.2.0", True, "2026-12-01"), ("v26.1.0", False, "2026-12-01")]
    hy = parse_releases("hysteria2", [rel("app/v2.9.0"), rel("core/v2.9.0"), rel("v2.9.0")])
    assert [r.tag for r in hy] == ["app/v2.9.0"]


def test_a_body_that_is_not_a_list_is_an_error() -> None:
    with pytest.raises(GithubError):
        parse_releases("xray", {"message": "Not Found"})


async def test_a_spent_rate_limit_names_its_reset(world: Any) -> None:
    world.github.status = 403
    world.github.headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1800003600"}
    with pytest.raises(GithubError) as info:
        await world.service.releases.page("xray", 1)
    assert info.value.rate_reset == 1800003600 and "rate limit" in str(info.value)


async def test_an_http_error_carries_githubs_message(world: Any) -> None:
    world.github.status = 404
    with pytest.raises(GithubError) as info:
        await world.service.releases.page("xray", 1)
    assert "HTTP 404" in str(info.value) and "API rate limit exceeded" in str(info.value)


async def test_a_page_says_whether_there_is_another(world: Any) -> None:
    world.github.pages[XRAY, 1] = [rel(f"v26.{i}.0") for i in range(30)]
    world.github.pages[XRAY, 2] = [rel("v25.1.0")]
    items, more = await world.service.releases.page("xray", 1)
    assert len(items) == 30 and more is True
    items, more = await world.service.releases.page("xray", 2)
    assert [r.tag for r in items] == ["v25.1.0"] and more is False


# ── the overview: the list, never /releases/latest ────────────────────────────


async def test_the_latest_stable_is_found_behind_newer_prereleases(world: Any) -> None:
    world.github.pages[XRAY, 1] = [rel("v26.3.0", pre=True), rel("v26.2.1", pre=True), rel("v26.1.0"), rel("v25.12.8")]
    o = await world.service.overview(ADMIN, "xray")
    assert o.state.version == "v25.10.15"
    assert o.stable is not None and o.stable.tag == "v26.1.0"
    assert o.prerelease is not None and o.prerelease.tag == "v26.3.0"


async def test_a_prerelease_older_than_the_stable_one_is_not_offered(world: Any) -> None:
    world.github.pages[XRAY, 1] = [rel("v26.1.0"), rel("v26.0.5", pre=True)]
    o = await world.service.overview(ADMIN, "xray")
    assert o.stable is not None and o.stable.tag == "v26.1.0" and o.prerelease is None


async def test_a_page_of_only_prereleases_looks_on_the_next_one(world: Any) -> None:
    world.github.pages[XRAY, 1] = [rel(f"v26.{30 - i}.0", pre=True) for i in range(30)]
    world.github.pages[XRAY, 2] = [rel("v25.12.1")]
    o = await world.service.overview(ADMIN, "xray")
    assert o.stable is not None and o.stable.tag == "v25.12.1"
    assert world.github.calls == [(XRAY, 1), (XRAY, 2)]


async def test_github_down_is_a_message_not_a_crash(world: Any) -> None:
    world.github.down = True
    o = await world.service.overview(ADMIN, "xray")
    assert o.stable is None and "Cannot connect" in o.error
    callback = FakeCallback("core:c:xray")
    await admin_rotation.core_component(callback, world.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert "Cannot connect" in text and "core:l:xray:1" in _callbacks(markup)


async def test_pages_are_cached_and_the_cache_is_bounded(world: Any) -> None:
    world.github.pages[XRAY, 1] = [rel("v26.1.0")]
    await world.service.release_page(ADMIN, "xray", 1)
    await world.service.overview(ADMIN, "xray")
    assert world.github.calls == [(XRAY, 1)], "one request for both"
    world.clock.now += CACHE_SECONDS + 1
    await world.service.release_page(ADMIN, "xray", 1)
    assert len(world.github.calls) == 2, "asked again once the entry expired"
    for page in range(1, 21):
        await world.service.release_page(ADMIN, "hysteria2", page)
    assert len(world.service._pages) <= CACHE_MAX


# ── the kept binaries ─────────────────────────────────────────────────────────


async def test_the_kept_binaries_are_listed_without_the_installed_one(world: Any) -> None:
    world.github.pages[XRAY, 1] = [rel("v26.1.0")]
    world.index.write_text(json.dumps({"xray": [
        {"version": "v25.10.15", "sha256": SHA_A, "size": 30 << 20, "saved": "2026-12-18T10:00:00Z"},
        {"version": "v25.9.0", "sha256": SHA_B, "size": 29 << 20, "saved": "2026-12-01T10:00:00Z"},
        {"version": "../../etc", "sha256": SHA_B, "size": 1},
        {"version": "v25.8.0", "sha256": "short", "size": 1},
    ]}))
    o = await world.service.overview(ADMIN, "xray")
    assert [k.version for k in o.kept] == ["v25.9.0"]
    callback = FakeCallback("core:c:xray")
    await admin_rotation.core_component(callback, world.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert "v25.9.0" in text and SHA_B[:16] in text and SHA_B not in text, "16 hex shown, never 64"
    assert _callbacks(markup) == ["core:v:xray:v26.1.0", "core:l:xray:1", "core:v:xray:v25.9.0", "core:menu"]


def test_a_missing_or_broken_index_lists_nothing(world: Any) -> None:
    assert world.service.kept("xray") == []
    world.index.write_text("{not json")
    assert world.service.kept("xray") == []


# ── a run: any version ────────────────────────────────────────────────────────


async def test_any_version_goes_to_the_helper_with_its_tag(world: Any) -> None:
    await world.service.start(ADMIN, "xray", "v25.9.0")
    await world.service.start(ADMIN, "hysteria2", "app/v2.7.1")
    await world.service.start(ADMIN, "geodata")
    await world.service.start(ADMIN, "xray")
    assert world.wizard.started == [("core", {"component": "xray", "version": "v25.9.0"}),
                                    ("core", {"component": "hysteria2", "version": "app/v2.7.1"}),
                                    ("core", {"component": "geodata"}), ("core", {"component": "xray"})]


@pytest.mark.parametrize(("component", "version"), [
    pytest.param("xray", "app/v2.9.0", id="the_other_cores_tag"),
    pytest.param("hysteria2", "v2.9.0", id="hysterias_tag_without_app"),
    pytest.param("xray", "v26.1", id="not_a_version"),
    pytest.param("geodata", "v26.1.0", id="geodata_has_no_version"),
    pytest.param("sing-box", "", id="not_a_core"),
])
async def test_a_bad_version_or_core_is_refused(world: Any, component: str, version: str) -> None:
    with pytest.raises(CoreUpdateError):
        await world.service.start(ADMIN, component, version)
    assert world.wizard.started == []


async def test_only_a_superadmin_sees_or_starts_anything(world: Any) -> None:
    for call in (world.service.overview(7, "xray"), world.service.release_page(7, "xray", 1),
                 world.service.start(7, "xray", "v26.1.0"), world.service.set_keep(7, 2), world.service.set_notify(7, True)):
        with pytest.raises(PermissionError):
            await call


async def test_the_versions_screen_marks_each_and_pages(world: Any) -> None:
    world.github.pages[XRAY, 2] = ([rel("v26.2.0", pre=True), rel("v25.10.15"), rel("v25.9.0")]
                                     + [rel(f"v24.{i}.0") for i in range(1, 28)])
    callback = FakeCallback("core:l:xray:2")
    await admin_rotation.core_versions(callback, world.services)  # type: ignore[arg-type]
    text, markup = callback.message.edits[-1]
    assert t("core_versions_title", name="Xray", page=2) in text
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert labels[0].startswith("⬆️ v26.2.0 🧪") and labels[1].startswith("✅ v25.10.15") and labels[2].startswith("⬇️ v25.9.0")
    data = _callbacks(markup)
    assert data[:3] == ["core:v:xray:v26.2.0", "core:c:xray", "core:v:xray:v25.9.0"]
    assert "core:l:xray:1" in data and "core:l:xray:3" in data
    assert all(len(d.encode()) <= 64 for d in data)


async def test_a_chosen_version_asks_for_totp_then_starts_the_plan(world: Any) -> None:
    callback = FakeCallback("core:v:hysteria2:app/v2.7.1")
    await admin_rotation.core_version(callback, _fsm(), world.services)  # type: ignore[arg-type]
    assert world.wizard.started == [], "not without the second factor"
    world.totp.elevated = True
    await admin_rotation.core_version(FakeCallback("core:v:hysteria2:app/v2.7.1"), _fsm(), world.services)  # type: ignore[arg-type]
    assert world.wizard.started == [("core", {"component": "hysteria2", "version": "app/v2.7.1"})]


# ── the settings ──────────────────────────────────────────────────────────────


async def test_keep_cycles_and_is_audited(world: Any) -> None:
    assert (await world.service.settings()).keep == 3
    seen = []
    for _ in range(4):
        callback = FakeCallback("core:keep")
        await admin_rotation.core_keep(callback, world.services)  # type: ignore[arg-type]
        seen.append((await world.service.settings()).keep)
    assert seen == [5, 1, 2, 3]
    stored = json.loads(await world.db.get_meta("core_update_settings") or "{}")
    assert stored == {"keep": 3, "notify": False}, "the helper reads exactly this"
    rows = await world.db.conn.execute_fetchall("SELECT action FROM audit_log WHERE action = 'core_update_settings'")
    assert len(rows) == 4


@pytest.mark.parametrize("keep", [0, 11, True])
async def test_keep_out_of_range_is_refused(world: Any, keep: Any) -> None:
    with pytest.raises(CoreUpdateError):
        await world.service.set_keep(ADMIN, keep)


async def test_a_broken_setting_reads_as_the_default(world: Any) -> None:
    await world.db.set_meta("core_update_settings", json.dumps({"keep": 99, "notify": "yes"}))
    settings = await world.service.settings()
    assert settings.keep == 3 and settings.notify is False


# ── the new-version notice ────────────────────────────────────────────────────


async def test_the_notice_is_off_by_default(world: Any) -> None:
    world.github.pages[XRAY, 1] = [rel("v26.1.0")]
    assert await world.service.tick() is False
    assert world.sent.told == [] and world.github.calls == []


async def test_a_new_stable_version_is_told_once(world: Any) -> None:
    await world.service.set_notify(ADMIN, True)
    world.github.pages[XRAY, 1] = [rel("v26.2.0", pre=True), rel("v26.1.0")]
    world.github.pages[HY2, 1] = [rel("app/v2.8.2")]
    assert await world.service.tick() is False, "never makes the wizard poll faster"
    assert world.sent.told == [("xray", "v26.1.0")], "the stable one; the prerelease and the installed hy2 are not told"
    await world.service.check_new_versions()
    assert world.sent.told == [("xray", "v26.1.0")], "not again within the interval"
    world.clock.now += NOTICE_EVERY_SECONDS + 1
    world.service._pages.clear()
    await world.service.check_new_versions()
    assert world.sent.told == [("xray", "v26.1.0")], "not again for the same version"
    world.clock.now += NOTICE_EVERY_SECONDS + 1
    world.service._pages.clear()
    world.github.pages[XRAY, 1] = [rel("v26.3.0"), rel("v26.1.0")]
    await world.service.check_new_versions()
    assert world.sent.told == [("xray", "v26.1.0"), ("xray", "v26.3.0")]


async def test_a_notice_that_could_not_be_sent_is_tried_again(world: Any) -> None:
    await world.service.set_notify(ADMIN, True)
    world.github.pages[XRAY, 1] = [rel("v26.1.0")]
    world.sent.fail = True
    await world.service.check_new_versions()
    world.sent.fail = False
    world.clock.now += NOTICE_EVERY_SECONDS + 1
    world.service._pages.clear()
    await world.service.check_new_versions()
    assert world.sent.told == [("xray", "v26.1.0")]


async def test_a_notice_no_admin_received_is_not_marked_told(world: Any) -> None:
    """Codex, PR #414: the bot's notice went through broadcast_to_admins, which swallows every
    send error — Telegram down, and the release was marked told and never sent again."""
    from services.relay_health import deliver_to_admins

    class Bot:
        def __init__(self) -> None:
            self.down, self.sent = True, []

        async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
            if self.down:
                raise RuntimeError("Telegram is down")
            self.sent.append((chat_id, text))

    bot = Bot()

    async def notify(component: str, tag: str) -> None:              # bot/app.py's _core_notify
        await deliver_to_admins(bot, {ADMIN, ADMIN + 1}, f"{component} {tag}")  # type: ignore[arg-type]

    world.service.notify = notify
    await world.service.set_notify(ADMIN, True)
    world.github.pages[XRAY, 1] = [rel("v26.1.0")]
    await world.service.check_new_versions()
    bot.down = False
    world.clock.now += NOTICE_EVERY_SECONDS + 1
    world.service._pages.clear()
    await world.service.check_new_versions()
    assert sorted(bot.sent) == [(ADMIN, "xray v26.1.0"), (ADMIN + 1, "xray v26.1.0")], "tried again"
    world.clock.now += NOTICE_EVERY_SECONDS + 1
    world.service._pages.clear()
    await world.service.check_new_versions()
    assert len(bot.sent) == 2, "told once it was delivered"


async def test_github_down_tells_nothing_and_breaks_nothing(world: Any) -> None:
    await world.service.set_notify(ADMIN, True)
    world.github.down = True
    assert await world.service.check_new_versions() is True
    assert world.sent.told == []


async def test_the_notice_toggle_is_audited(world: Any) -> None:
    callback = FakeCallback("core:notify")
    await admin_rotation.core_notify(callback, world.services)  # type: ignore[arg-type]
    assert (await world.service.settings()).notify is True
    text, _markup = callback.message.edits[-1]
    assert t("core_settings_line", keep=3, notify=t("core_on")) in text
    rows = await world.db.conn.execute_fetchall("SELECT action FROM audit_log WHERE action = 'core_update_settings'")
    assert len(rows) == 1
