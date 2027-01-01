"""The page a browser gets at the address of a subscription, and what the apps are told besides the keys: the support, an
announcement and the address of that page (docs/subscription.md). Over HTTP, from the endpoint's own process."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, unquote

import pytest
from access_world import ADMIN, ANN, MOD, NOW, World
from qr_decode import decode_modules
from qrcode.constants import ERROR_CORRECT_M
from test_relay_subscriptions import _callbacks
from test_subscription_formats import BOX, CLASH
from test_subscription_reason import GB, Answer, fetch
from test_template_editing import _State
from test_template_text_editor import _Callback, _typed

from bot.fsm.states import SubscriptionInfoStates
from bot.handlers import admin_subscription_info as panel
from i18n import t
from models.dto import KeyBundle
from models.enums import QuotaPeriod
from repositories.failover import META_SUB_BACKUP_HOST, FailoverRepository
from services.errors import AccessDenied, InvalidOperation
from services.subscription_info import (
    ANNOUNCE_LINES,
    ANNOUNCE_MAX,
    META_INFO,
    NO_INFO,
    SubscriptionInfo,
    SubscriptionInfoService,
    read_announce,
    read_info,
    read_support,
)
from utils.display_time import DEFAULT_ZONE, parse_zone, use_zone

CHROME = "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Mobile Safari/537.36"
BROWSER = {"User-Agent": CHROME, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}
HAPP, INCY, TUN, ANY = ({"User-Agent": agent} for agent in ("Happ/3.1.0", "INCY/2.4/ios", "v2raytun/ios", "curl/8"))
HOST = "vpn.example.com"
SUPPORT, ANNOUNCE = "https://t.me/helper", "Завтра с 3 до 4 утра\nобновим сервер 🛠"


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    pair = {name: tmp_path / name for name in ("subscription_tls_cert", "subscription_tls_key")}  # a public port wants them, nothing here reads them
    world = await World.open(tmp_path, subscription_rate_limit_seconds=0, hysteria2_sni=HOST, subscription_public_port=2096, **pair)
    yield world
    await world.db.close()


@pytest.fixture(autouse=True)
def _zone() -> Iterator[None]:
    yield
    use_zone(parse_zone(DEFAULT_ZONE))


@pytest.fixture
def info(world: World) -> SubscriptionInfoService:
    return SubscriptionInfoService(store=world.db, users=world.users, audit=world.audit)


@dataclass
class Page(HTMLParser):
    """What a browser would make of the document."""

    source: str
    tags: list[str] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)
    facts: dict[str, str] = field(default_factory=dict)
    texts: list[str] = field(default_factory=list)
    lang: str = ""
    path: str = ""
    _in: list[str] = field(default_factory=list)
    _href: str = ""

    def __post_init__(self) -> None:
        super().__init__()
        self.feed(self.source)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        said = {name: value or "" for name, value in attrs}
        assert not {name for name in said if name.startswith("on") or name in ("style", "src", "srcset", "action")}, "nothing runs or loads"
        self.tags.append(tag)
        self.lang = said.get("lang", self.lang)
        self._href = said["href"] if tag == "a" else ""
        if said.get("fill") == "#000":
            self.path = said["d"]
        if tag not in ("meta", "path"):
            self._in.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag != "path":
            assert self._in.pop() == tag

    def handle_data(self, data: str) -> None:
        if not data.strip():
            return
        where = self._in[-1]
        if where == "a":
            self.links[data] = self._href
        elif where == "dd":
            self.facts[self.texts[-1]] = data
        self.texts.append(data)

    @property
    def qr(self) -> str:
        runs = [tuple(map(int, run)) for run in re.findall(r"M(\d+) (\d+)h(\d+)v1h-\d+z", self.path)]
        size = max(y for _, y, _ in runs) + 1 + 4
        modules = [[False] * size for _ in range(size)]
        for x, y, length in runs:
            modules[y][x:x + length] = [True] * length
        assert all(not any(row) for row in (*modules[:4], *modules[-4:])), "the quiet zone"
        return decode_modules([row[4:-4] for row in modules[4:-4]], error_correction=ERROR_CORRECT_M)


async def _page(world: World, bundle: KeyBundle) -> Page:
    answer = await fetch(world, bundle, BROWSER)
    assert answer.status == 200 and answer.headers["Content-Type"] == "text/html; charset=utf-8"
    return Page(answer.body)


def _address(bundle: KeyBundle, host: str = HOST) -> str:
    return f"https://{host}:2096/sub/{bundle.token}"


# ── who gets it ───────────────────────────────────────────────────────────────


async def test_a_browser_gets_the_page_and_an_app_its_servers(world: World) -> None:
    bundle = await world.bundle()
    links = await fetch(world, bundle, ANY)
    assert (await _page(world, bundle)).texts
    assert await fetch(world, bundle, {**BROWSER, "Accept": BROWSER["Accept"].replace("text/html", "TEXT/HTML")}) == await fetch(world, bundle, BROWSER)
    # Java's own HTTP client, and an app that looks like nothing known: they want servers.
    java = {"User-Agent": "Java/21.0.5", "Accept": "text/html, image/gif, image/jpeg, *; q=.2, */*; q=.2"}
    for asks in (java, {**BROWSER, "User-Agent": "Happ/3.1.0"}, {"User-Agent": CHROME}, {"User-Agent": CHROME, "Accept": "*/*"}):
        assert await fetch(world, bundle, asks) == links, asks
    # A path names the format, whoever asks.
    assert await fetch(world, bundle, BROWSER, "/base64") == links
    assert (await fetch(world, bundle, BROWSER, "/mihomo")).headers["Content-Type"].startswith("application/yaml")


async def test_no_page_says_that_a_subscription_exists(world: World) -> None:
    bundle = await world.bundle()
    nobody = await fetch(world, "A" * 43, ANY)
    assert (nobody.status, nobody.body) == (404, "")
    assert await fetch(world, "A" * 43, BROWSER) == nobody
    # Its keys cannot be read, and then it has none at all: an app gets nothing either.
    for damage in ("UPDATE vpn_keys SET payload_json = '{}', uuid = NULL", "UPDATE vpn_keys SET status = 'revoked'"):
        await world.db.conn.execute(damage)
        await world.db.commit()
        assert await fetch(world, bundle, ANY) == await fetch(world, bundle, BROWSER) == nobody, damage
    await world.bundles.revoke_bundle(ADMIN, bundle.id)
    assert await fetch(world, bundle, BROWSER) == nobody


@pytest.mark.parametrize("settings", [{"subscription_public_port": 0}, {"hysteria2_sni": "", "hysteria2_host": ""}], ids=["port", "name"])
async def test_without_a_public_address_there_is_no_page(world: World, settings: dict[str, Any]) -> None:
    bundle = await world.bundle()
    world.settings = replace(world.settings, **settings)
    assert await fetch(world, bundle, BROWSER) == await fetch(world, bundle, ANY)


# ── what is on it ─────────────────────────────────────────────────────────────


async def test_what_the_page_says(world: World) -> None:
    bundle = await world.bundle()
    page = await _page(world, bundle)
    address = _address(bundle)
    assert page.lang == "ru" and page.texts.count(bundle.label) == 2 and "✅ Работает" in page.texts
    assert page.facts == {"Срок": "бессрочно"}, "nothing has ever been measured"
    assert page.qr == address and page.texts[-1] == address
    quoted = quote(address, safe="")
    assert page.links == {
        "Happ": f"happ://add/{address}", "INCY": f"incy://add/{address}", "v2RayTun": f"v2raytun://import/{address}",
        "Streisand": f"streisand://import/{address}", "Hiddify": f"hiddify://import/{address}",
        "Stash": f"stash://install-config?url={quoted}", "Clash": f"clash://install-config?url={quoted}",
        "sing-box": f"sing-box://import-remote-profile?url={quoted}#{bundle.label}"}
    # A link of a single key would be a way around the device limit.
    for key in await world.bundles_repo.list_keys_of_bundle(bundle.id):
        secrets = {key.uuid, key.payload.get("secret"), key.email_label} - {None, ""}
        assert secrets and not any(str(secret) in page.source for secret in secrets)
    assert "vless://" not in page.source and "hysteria2://" not in page.source


async def test_the_page_loads_and_runs_nothing(world: World) -> None:
    bundle = await world.bundle()
    answer = await fetch(world, bundle, BROWSER)
    page = Page(answer.body)
    assert set(page.tags) <= {"html", "head", "meta", "title", "style", "body", "main", "section", "h1", "h2", "p", "dl", "dt", "dd", "nav",
                              "a", "svg", "path", "code"}
    style = re.findall(r"<style>(.*?)</style>", answer.body, re.DOTALL)
    assert len(style) == 1 and "url(" not in style[0] and "@import" not in style[0]
    digest = base64.b64encode(hashlib.sha256(style[0].encode()).digest()).decode()
    assert answer.headers["Content-Security-Policy"] == (
        f"default-src 'none'; style-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    assert {name: answer.headers[name] for name in ("Cache-Control", "Referrer-Policy", "X-Robots-Tag", "X-Content-Type-Options")} == {
        "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff"}


async def test_the_traffic_and_the_term_are_the_ones_the_bot_shows(world: World) -> None:
    bundle = await world.bundle()
    await world.traffic.upsert_success(
        key_id=(await world.bundles_repo.list_keys_of_bundle(bundle.id))[0].id, downloaded_bytes=5 * GB, uploaded_bytes=GB // 2,
        raw_downloaded_bytes=None, raw_uploaded_bytes=None, now=NOW, source="test")
    await world.access.set_bundle_expiry(ADMIN, bundle.id, datetime.fromisoformat("2027-01-30T12:00:00+00:00"))
    assert (await _page(world, bundle)).facts == {"Трафик": "5.5 GB за всё время", "Срок": "до 30 января"}
    await world.access.set_quota(ADMIN, ANN, 100 * GB, QuotaPeriod.MONTH)
    await world.db.conn.execute("UPDATE user_limits SET used_down_bytes = ?", (12 * GB + GB // 2,))
    await world.db.commit()
    assert (await _page(world, bundle)).facts["Трафик"] == "12,5 из 100 ГБ, сброс 1 января"


async def test_a_stopped_subscription_says_why_in_the_language_of_its_owner(world: World, info: SubscriptionInfoService) -> None:
    bundle = await world.bundle()
    await info.set_announce(ADMIN, ANNOUNCE)
    await world.access.pause_bundle(ADMIN, bundle.id, datetime.fromisoformat("2027-01-04T22:00:00+00:00"))
    page = await _page(world, bundle)
    assert "⏸ Подписка приостановлена, вернётся 5 января в 01:00 МСК" in page.texts and "✅ Работает" not in page.texts
    assert page.qr == _address(bundle), "the apps are told the same, and it can be added meanwhile"
    await world.db.conn.execute("UPDATE users SET language = 'en' WHERE telegram_user_id = ?", (ANN,))
    await world.db.commit()
    page = await _page(world, bundle)
    assert page.lang == "en" and "⏸ Subscription paused, back on 5 January at 01:00 MSK" in page.texts


async def test_with_a_device_limit_only_apps_that_say_their_device_are_offered(world: World) -> None:
    bundle = await world.bundle()
    await world.devices.set_limit(ADMIN, ANN, 1)
    page = await _page(world, bundle)
    assert list(page.links) == ["Happ", "INCY", "v2RayTun"]
    assert (await fetch(world, bundle, {**HAPP, "X-HWID": "phone-0001"})).reason == "", "the browser has taken no place"
    assert list((await _page(world, bundle)).links) == ["Happ", "INCY", "v2RayTun"], "and the page opens with none left"


async def test_everything_from_the_database_is_escaped(world: World, info: SubscriptionInfoService) -> None:
    bundle = await world.bundle()
    evil = "\"'><script>alert(1)</script>&amp;"
    await world.db.conn.execute("UPDATE key_bundles SET label = ?", (evil,))
    await world.db.commit()
    await info.set_announce(ADMIN, evil)
    await info.set_support(ADMIN, f"https://help.example/{evil}")
    page = await _page(world, bundle)
    assert "script" not in page.tags and page.texts.count(evil) == 2 and f"📣 {evil}" in page.texts
    assert page.links[t("page_support")] == f"https://help.example/{evil}"
    assert unquote(page.links["sing-box"].partition("#")[2]) == evil


async def test_the_address_is_the_one_the_person_came_by(world: World) -> None:
    """Through a relay when it is one of ours and in the certificate: the other names may be closed where they are."""
    bundle = await world.bundle()
    await world.db.set_meta(META_SUB_BACKUP_HOST, "ru.example.com")
    await FailoverRepository(world.db).set_cert_names((HOST, "ru.example.com"))
    for host, expected in (("ru.example.com:2096", "ru.example.com"), ("evil.example", HOST), (HOST, HOST)):
        assert Page((await fetch(world, bundle, {**BROWSER, "Host": host})).body).qr == _address(bundle, expected), host


# ── the headers ───────────────────────────────────────────────────────────────


def _said(answer: Answer) -> dict[str, str]:
    said = {name: answer.headers[name] for name in ("support-url", "announce", "profile-web-page-url") if name in answer.headers}
    if "announce" in said:
        kind, _, text = said["announce"].partition(":")
        assert kind == "base64"
        said["announce"] = base64.b64decode(text, validate=True).decode()
    return said


async def test_the_apps_are_told_only_what_the_admin_has_set(world: World, info: SubscriptionInfoService) -> None:
    bundle = await world.bundle()
    apps = (HAPP, INCY, TUN, CLASH, BOX, ANY)
    before = [await fetch(world, bundle, app) for app in apps]
    assert [_said(answer) for answer in before] == [{}] * len(apps)

    await info.set_support(ADMIN, "@helper")
    await info.set_announce(ADMIN, ANNOUNCE)
    await info.set_page(ADMIN, True)
    told = {"support-url": SUPPORT, "announce": ANNOUNCE, "profile-web-page-url": _address(bundle)}
    after = [await fetch(world, bundle, app) for app in apps]
    assert [_said(answer) for answer in after] == [told] * len(apps)
    assert [answer.body for answer in after] == [answer.body for answer in before]
    assert _said(await fetch(world, bundle, CLASH, "/singbox"))["profile-web-page-url"] == _address(bundle), "the page, not the format"

    page = await _page(world, bundle)
    assert f"📣 {ANNOUNCE}" in page.texts and page.links[t("page_support")] == SUPPORT

    await info.set_support(ADMIN, None)
    await info.set_announce(ADMIN, None)
    await info.set_page(ADMIN, False)
    assert [await fetch(world, bundle, app) for app in apps] == before, "byte for byte"


async def test_a_reason_goes_before_the_announcement(world: World, info: SubscriptionInfoService) -> None:
    bundle = await world.bundle()
    await info.set_announce(ADMIN, ANNOUNCE)
    await info.set_support(ADMIN, SUPPORT)
    await world.access.pause_bundle(ADMIN, bundle.id)
    stopped = await fetch(world, bundle, HAPP)
    assert stopped.reason == "⏸ Подписка приостановлена" and stopped.headers["support-url"] == SUPPORT
    await world.access.resume_bundle(ADMIN, bundle.id)
    assert _said(await fetch(world, bundle, HAPP))["announce"] == ANNOUNCE


# ── the setting ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("typed", "address"), [
    ("@helper", SUPPORT), (" t.me/helper\n", SUPPORT), ("T.me/helper", "https://T.me/helper"), ("https://t.me/helper", SUPPORT),
    ("https://help.example:8443/vpn?from=app#top", "https://help.example:8443/vpn?from=app#top"),
    ("", None), ("helper", None), ("@he", None), ("http://t.me/helper", None), ("javascript:alert(1)", None), ("https://", None),
    ("https://[::1", None), ("https://помощь.рф", None), ("https://help.example/a b", None), ("https://help.example/\nX-Evil: 1", None),
    ("https://help.example/" + "a" * 200, None),
], ids=range(16))
def test_what_is_an_address_of_the_support(typed: str, address: str | None) -> None:
    if address is not None:
        assert read_support(typed) == address == read_support(address)
        return
    with pytest.raises(InvalidOperation) as refused:
        read_support(typed)
    assert refused.value.key == "sub_err_support"


def test_what_is_an_announcement() -> None:
    assert read_announce("  Раз \x07 \r\n два\u2028три 👨‍👩‍👧 \n") == "Раз\nдва\nтри 👨‍👩‍👧"
    assert read_announce("я" * ANNOUNCE_MAX) == "я" * ANNOUNCE_MAX
    for text in ("", " \n ", "я" * (ANNOUNCE_MAX + 1), "\n".join("я" * (ANNOUNCE_LINES + 1))):
        with pytest.raises(InvalidOperation) as refused:
            read_announce(text)
        assert refused.value.key == "sub_err_announce"
        assert set(refused.value.params) == {"length", "lines"}


@pytest.mark.parametrize("raw", [None, "", "{", "[]", "null", "1", json.dumps({"support": "http://x", "announce": "я" * 201, "page": "yes"}),
                                 json.dumps({"support": 1, "announce": ["x"], "page": 1})], ids=range(8))
def test_what_could_not_have_been_set_is_not_set(raw: str | None) -> None:
    assert read_info(raw) == NO_INFO


async def test_only_a_superadmin_sets_it_and_it_is_written_down(world: World, info: SubscriptionInfoService) -> None:
    for actor in (MOD, ANN):
        for change in (info.set_support(actor, SUPPORT), info.set_announce(actor, ANNOUNCE), info.set_page(actor, True)):
            with pytest.raises(AccessDenied):
                await change
    assert await world.db.get_meta(META_INFO) is None
    await info.set_support(ADMIN, "@helper")
    await info.set_page(ADMIN, True)
    assert await info.get() == SubscriptionInfo(support=SUPPORT, page=True)
    assert (await world.actions()).count("subscription_info") == 2 and await world.details("subscription_info") == {"actor": ADMIN, "page": True}


async def test_the_screen(world: World, info: SubscriptionInfoService, monkeypatch: pytest.MonkeyPatch) -> None:
    async def allow(*_args: object, **_kwargs: object) -> bool:
        return True

    monkeypatch.setattr(panel, "ensure_private_callback", allow)
    monkeypatch.setattr(panel, "ensure_private_message", allow)
    services: Any = SimpleNamespace(users=world.users, settings=world.settings, subscription_info=info)
    state: Any = _State()

    async def pressed(handler: Any, what: str) -> tuple[str, list[str]]:
        callback = _Callback(f"admin:aio:say{what}", ADMIN)
        await handler(callback, state, services)
        text, markup = callback.message.edits[-1]
        return text, [data.removeprefix("admin:aio:say") for data in _callbacks(markup)]

    async def typed(text: str) -> tuple[str, list[str]]:
        message = _typed(text)
        message.from_user = SimpleNamespace(id=ADMIN)
        await panel.info_input(message, state, services)
        said, markup = message.sent[-1]
        return said, [data.removeprefix("admin:aio:say") for data in _callbacks(markup)]

    text, buttons = await pressed(panel.info_menu, "")
    assert text.count(t("say_none")) >= 2 and t("say_page_off") in text
    assert buttons == [":support", ":announce", ":page:1", "admin:aio"]

    assert await pressed(panel.info_ask, ":support") == (t("say_ask_support"), [""])
    text, buttons = await typed("http://nope")
    assert t("sub_err_support") in text and buttons == [""] and await state.get_state() == SubscriptionInfoStates.support.state
    text, buttons = await typed("@helper")
    assert SUPPORT in text and buttons == [":support", ":support:off", ":announce", ":page:1", "admin:aio"] and await state.get_state() is None

    await pressed(panel.info_ask, ":announce")
    text, _ = await typed("я" * 201)
    assert t("sub_err_announce", length=201, lines=1) in text
    text, _ = await typed("<b>Завтра</b>")
    assert "&lt;b&gt;Завтра&lt;/b&gt;" in text
    assert "&lt;b&gt;Завтра&lt;/b&gt;" in (await pressed(panel.info_ask, ":announce"))[0], "what there is, to be changed"
    await pressed(panel.info_menu, "")
    assert await state.get_state() is None, "«Отмена» ends the question"

    text, buttons = await pressed(panel.info_set, ":page:1")
    assert t("say_page_on") in text and ":page:0" in buttons
    for data in (":page:0", ":announce:off", ":support:off"):
        text, buttons = await pressed(panel.info_set, data)
    assert buttons == [":support", ":announce", ":page:1", "admin:aio"] and await info.get() == NO_INFO
