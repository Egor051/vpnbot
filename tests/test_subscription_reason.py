"""A subscription whose keys are all suspended says why instead of giving servers (docs/access-limits.md): what
a client app gets over HTTP from the endpoint, a process of its own that only reads the bot's database."""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

import pytest
from access_world import ADMIN, ANN, BOB, MB, NOW, World
from aiohttp.test_utils import TestClient, TestServer

from models.dto import KeyBundle
from models.enums import KeyBundleKind, QuotaPeriod
from services.display_zone import META_KEY
from subscription_server.config import load_config
from subscription_server.server import build_app
from subscription_server.store import ReadOnlyBundleStore
from utils.display_time import DEFAULT_ZONE, parse_zone, use_zone

GB = 1024 * MB
AT = datetime.fromisoformat(NOW)
# As the plan gives it, not as the code has it.
ENTRY = "vless://00000000-0000-0000-0000-000000000000@192.0.2.1:1?encryption=none&security=none&type=tcp#"


@dataclass(frozen=True)
class Answer:
    status: int
    body: str
    headers: dict[str, str]

    @property
    def lines(self) -> list[str]:
        return base64.b64decode(self.body, validate=True).decode().splitlines()

    @property
    def reason(self) -> str:
        """The reason an app shows, the same in the entry and in the header; "": links are served."""
        if not self.lines[0].startswith(ENTRY):
            assert "announce" not in self.headers
            return ""
        (entry,) = self.lines
        text = entry.removeprefix(ENTRY)
        assert text.isascii() and "#" not in text and " " not in text, "an app that reads the link takes it whole"
        kind, _, announced = self.headers["announce"].partition(":")
        assert (kind, base64.b64decode(announced, validate=True).decode()) == ("base64", unquote(text))
        return unquote(text)


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    world = await World.open(tmp_path, subscription_rate_limit_seconds=0)
    yield world
    await world.db.close()


@pytest.fixture(autouse=True)
def _zone() -> Iterator[None]:
    yield
    use_zone(parse_zone(DEFAULT_ZONE))


async def fetch(world: World, bundle: KeyBundle | str, headers: Mapping[str, str] | None = None, path: str = "") -> Answer:
    """What an app gets that sends *headers*. *path*: what follows the token."""
    store = ReadOnlyBundleStore(world.db.path)
    await store.connect()
    app = build_app(store, load_config(world.settings), clock=datetime.fromisoformat(world.clock.value).timestamp)
    try:
        async with TestClient(TestServer(app)) as client:
            answer = await client.get(f"/sub/{bundle if isinstance(bundle, str) else bundle.token}{path}", headers=headers)
            said = {name: value for name, value in answer.headers.items() if name not in ("Date", "Content-Length")}
            return Answer(answer.status, await answer.text(), said)
    finally:
        await store.close()


async def test_a_pause_is_said_and_a_revoke_is_not(world: World) -> None:
    bundle, others = await world.bundle(kind=KeyBundleKind.EXTENDED), await world.bundle(BOB)
    before = await fetch(world, bundle)
    assert before.reason == "" and len(before.lines) == 5

    await world.access.pause_bundle(ADMIN, bundle.id)

    stopped = await fetch(world, bundle)
    assert (stopped.status, stopped.reason) == (200, "⏸ Подписка приостановлена")
    assert stopped.headers["Cache-Control"] == "no-store" and stopped.headers["Profile-Title"] == bundle.label
    assert stopped.headers["Profile-Update-Interval"] == "1", "the servers are back in the app soon after the return"
    assert (await fetch(world, others)).reason == ""

    await world.access.resume_bundle(ADMIN, bundle.id)
    assert await fetch(world, bundle) == before, "byte for byte"

    await world.access.pause_bundle(ADMIN, bundle.id)
    await world.bundles.revoke_bundle(ADMIN, bundle.id)
    revoked, unknown = await fetch(world, bundle), await fetch(world, "x" * 43)
    assert revoked == unknown and (revoked.status, revoked.body) == (404, "")


async def test_every_reason_in_the_language_of_the_owner(world: World) -> None:
    bundle = await world.bundle(expires_at="2027-03-01T00:00:00+03:00")
    keys = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    access = world.access

    async def said() -> tuple[str, str]:
        texts = []
        for language in ("en", None):
            await world.users_repo.set_language(ANN, language, NOW)
            texts.append((await fetch(world, bundle)).reason)
        return texts[1], texts[0]

    await access.pause_user(ADMIN, ANN, AT + timedelta(days=7))
    assert await said() == ("⏸ Доступ приостановлен, вернётся 6 января в 15:00 МСК", "⏸ Access paused, back on 6 January at 15:00 MSK")
    await access.pause_user(ADMIN, ANN)
    assert await said() == ("⏸ Доступ приостановлен", "⏸ Access paused")
    await access.resume_user(ADMIN, ANN)

    for key in keys:  # one by one: for the subscription that is the same
        await access.pause_key(ADMIN, key.id, datetime.fromisoformat("2027-01-05T00:00:00+03:00"))
    assert await said() == ("⏸ Подписка приостановлена, вернётся 5 января", "⏸ Subscription paused, back on 5 January")
    for key in keys:
        await access.resume_key(ADMIN, key.id)

    await access.set_quota(ADMIN, ANN, 100 * GB, QuotaPeriod.MONTH)
    await world.db.conn.execute("UPDATE user_limits SET used_down_bytes = quota_bytes")
    await world.db.commit()
    await access.settle_due()
    assert await said() == ("⏸ Закончился трафик, вернётся 1 января", "⏸ Out of traffic, back on 1 January")
    # The subscription's own pause lasts longer than the traffic is out.
    await access.pause_bundle(ADMIN, bundle.id, datetime.fromisoformat("2027-01-09T00:00:00+03:00"))
    assert (await said())[0] == "⏸ Закончился трафик, вернётся 9 января"
    await access.clear_quota(ADMIN, ANN)
    await access.resume_bundle(ADMIN, bundle.id)

    world.clock.shift(days=100)
    await world.expiry.suspend_expired_keys()
    assert await said() == ("⏸ Срок истёк 1 марта", "⏸ Expired on 1 March")


async def test_the_keys_that_work_are_served_without_a_reason(world: World) -> None:
    bundle = await world.bundle()
    first, _ = await world.bundles_repo.list_keys_of_bundle(bundle.id)
    before = await fetch(world, bundle)
    await world.access.pause_key(ADMIN, first.id)
    served = await fetch(world, bundle)
    assert served.reason == "" and set(served.lines) < set(before.lines) and len(served.lines) == 1
    assert served.headers == before.headers


async def test_with_a_quota_the_app_shows_what_is_used_of_it(world: World) -> None:
    bundle = await world.bundle()
    await world.traffic.upsert_success(
        key_id=(await world.bundles_repo.list_keys_of_bundle(bundle.id))[0].id, downloaded_bytes=5 * GB, uploaded_bytes=GB,
        raw_downloaded_bytes=None, raw_uploaded_bytes=None, now=NOW, source="test")
    info = "Subscription-Userinfo"
    of_all_time = f"upload={GB}; download={5 * GB}"
    assert (await fetch(world, bundle)).headers[info] == of_all_time

    await world.access.set_quota(ADMIN, ANN, 100 * GB, QuotaPeriod.MONTH)
    await world.db.conn.execute("UPDATE user_limits SET used_down_bytes = 7, used_up_bytes = 3")
    await world.db.commit()
    assert (await fetch(world, bundle)).headers[info] == f"upload=3; download=7; total={100 * GB}"
    # The month is over, and the pass of the minute has not come yet.
    world.clock.shift(days=3)
    assert (await fetch(world, bundle)).headers[info] == f"upload=0; download=0; total={100 * GB}"
    assert (await world.limits_of()).used_bytes == 10, "the endpoint only reads"

    # A pause alone is no quota.
    await world.access.clear_quota(ADMIN, ANN)
    await world.access.pause_user(ADMIN, ANN)
    stopped = await fetch(world, bundle)
    assert stopped.reason and stopped.headers[info] == of_all_time


async def test_the_days_are_of_the_time_zone_of_the_bot(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """The zone is the bot's setting: this process reads it, and a change takes effect at the next request."""
    bundle = await world.bundle()
    await world.access.pause_bundle(ADMIN, bundle.id, datetime.fromisoformat("2027-01-04T22:00:00+00:00"))
    store = ReadOnlyBundleStore(world.db.path)
    await store.connect()
    app = build_app(store, load_config(world.settings), clock=AT.timestamp)
    try:
        async with TestClient(TestServer(app)) as client:
            for zone, day in ((None, "5 января в 01:00 МСК"), ("UTC+2", "5 января"), ("Mars/Olympus", "5 января в 01:00 МСК"),
                              ("Asia/Tokyo", "5 января в 07:00 UTC+9")):
                if zone is not None:
                    await world.db.set_meta(META_KEY, zone)
                for _ in range(2):
                    text = await (await client.get(f"/sub/{bundle.token}")).text()
                    assert unquote(base64.b64decode(text).decode()).endswith(f"вернётся {day}"), zone
    finally:
        await store.close()
    assert caplog.text.count("Mars/Olympus") == 1, "said once, not at every request"
