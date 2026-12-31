"""The traffic of an account is ONE number of bytes wherever it is shown.

A person saw 999.32 GB and 1.12 TB in the cabinet and 1148,5 GB in the client app: the count was
right, the screens were not. Everything here runs on one real database, through the real handlers
and the real subscription endpoint: the cabinet, the user card, the subscription's screen (all
three ways onto it), the dashboard's top and ``Subscription-Userinfo``.

The amounts are below 1 KB on purpose: the screens then print the exact number of bytes.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import relay_services
from test_key_bundle_ui import _Callback, _State
from test_subscription_server import ADMIN, OWNER, _Audit, _client, _Harness, _Modules, _seed, _Users

from bot.formatters import dashboard_traffic_lines
from bot.handlers.admin import user_card_view
from bot.handlers.callbacks import cancel_callback
from bot.handlers.key_bundles import open_bundle
from bot.handlers.keys import edit_fp_select
from bot.handlers.settings import _build_cabinet_text
from bot.rate_limit import RateLimiter
from i18n import t
from models.dto import KeyTrafficStatsView, OwnerTrafficTotals, User, VpnKey
from models.enums import VpnKeyStatus, VpnKeyType
from repositories.dashboard import DashboardRepository
from services.errors import AccessDenied
from services.key_bundle_views import KeyBundleViewService
from services.vpn_keys import VpnKeyQueryService

pytestmark = pytest.mark.timeout(60)
NOW = "2026-01-01T00:00:00+00:00"

# (↓, ↑) of what the fixture's owner has moved.
IN_BUNDLE = (300, 30)
OUTSIDE = (40, 4)
ARCHIVED = (200, 20)
PARKED = (70, 7)  # a row left in status='deleted': in no figure
TOTAL = (IN_BUNDLE[0] + OUTSIDE[0] + ARCHIVED[0], IN_BUNDLE[1] + OUTSIDE[1] + ARCHIVED[1])


class _People(_Users):
    async def require_moderator_or_admin(self, user_id: int) -> User:
        assert user_id == ADMIN
        return await self.require_approved_or_admin(user_id)


class _Traffic:
    """TrafficStatsService: a refresh stores the counters the backends answered with (*fresh*:
    more bytes of the first key), as the real one does, and returns the views."""

    def __init__(self, harness: _Harness) -> None:
        self.stats = harness.traffic
        self.fresh = 0

    async def refresh_views(self, keys: list[VpnKey]) -> list[KeyTrafficStatsView]:
        if self.fresh:
            known = (await self.stats.list_by_key_ids([keys[0].id]))[keys[0].id]
            await _moved(self.stats, keys[0].id, known.downloaded_bytes + self.fresh, known.uploaded_bytes)
        cached = await self.cached_for_keys(keys)
        return [KeyTrafficStatsView(key=key, owner=None, stats=cached.get(key.id)) for key in keys]

    async def cached_for_keys(self, keys: list[VpnKey]) -> dict[int, Any]:
        return await self.stats.list_by_key_ids([key.id for key in keys])


async def _moved(stats: Any, key_id: int, down: int, up: int) -> None:
    await stats.upsert_success(key_id=key_id, downloaded_bytes=down, uploaded_bytes=up, raw_downloaded_bytes=None,
                               raw_uploaded_bytes=None, now=NOW, source="test")


class _Account:
    def __init__(self, harness: _Harness, client: Any) -> None:
        self.harness, self.client = harness, client
        users: Any = _People()
        self.traffic = _Traffic(harness)
        self.added = 0
        self.services: Any = SimpleNamespace(
            settings=harness.settings, users=users, modules=_Modules(), relays=relay_services(), audit=_Audit(),
            vpn_keys=VpnKeyQueryService(vpn_keys=harness.vpn_keys, users=users),
            key_bundle_views=KeyBundleViewService(bundles=harness.bundles, users=users, settings=harness.settings, audit=_Audit()),  # type: ignore[arg-type]
            key_bundles=SimpleNamespace(change_fingerprint=self._fingerprint),
            traffic_stats=self.traffic,
            proxy=SimpleNamespace(get_user_proxy_stats=self._no_proxies),
            trial_access=SimpleNamespace(can_request_trial=self._yes),
        )

    async def _fingerprint(self, _actor: int, bundle_id: int, _fp: str) -> tuple[Any, int]:
        return await self.harness.bundles.get_by_id(bundle_id), 1

    async def _no_proxies(self, _user_id: int) -> Any:
        return SimpleNamespace(accesses=())

    async def _yes(self, _user_id: int) -> bool:
        return True

    async def add_key(self, name: str, owner: int = OWNER) -> int:
        self.added += 1
        key = await self.harness.vpn_keys.create_pending(
            owner_user_id=owner, username=f"user{owner}", key_type=VpnKeyType.XRAY, note=None, payload={}, public_payload={},
            created_by=ADMIN, now=NOW, uuid=f"00000000-0000-4000-9000-{self.added:012d}", email_label=name)
        return key.id

    # ── every place that shows it ────────────────────────────────────────────

    async def cabinet(self) -> str:
        return await _build_cabinet_text(self.services, await self.services.users.get_user(OWNER))

    async def user_card(self) -> str:
        return (await user_card_view(self.services, ADMIN, OWNER))[0]

    async def subscription(self, way: str = "open", actor: int = OWNER) -> str:
        bundle_id = self.harness.bundle_id
        if way == "open":
            callback = _Callback(f"bundle:open:{bundle_id}", actor)
            await open_bundle(callback, self.services, RateLimiter())  # type: ignore[arg-type]
        elif way == "cancel":
            callback = _Callback("cancel", actor)
            state = _State({"cancel_target": f"bundle:open:{bundle_id}"})
            await cancel_callback(callback, state, RateLimiter(), self.services)  # type: ignore[arg-type]
        else:
            callback = _Callback("fp:chrome", actor)
            await edit_fp_select(callback, _State({"bundle_id": bundle_id}), self.services, RateLimiter())  # type: ignore[arg-type]
        assert callback.alerts == []
        return callback.message.last_text

    async def userinfo(self) -> tuple[int, int]:
        """(download, upload) of the header a client app reads."""
        header = (await self.client.get(f"/sub/{self.harness.token}")).headers["Subscription-Userinfo"]
        assert "total=" not in header
        fields = dict(part.split("=") for part in header.split("; "))
        return int(fields["download"]), int(fields["upload"])

    async def top(self) -> dict[int, int]:
        return {entry.user_id: entry.total_bytes for entry in await DashboardRepository(self.harness.db).top_users_by_traffic()}

    async def everywhere(self, down: int, up: int) -> None:
        """Every place shows exactly *down* and *up*."""
        line = account_line(down, up)
        assert line in (await self.cabinet()).splitlines()
        assert line in (await self.user_card()).splitlines()
        for way in WAYS:
            assert line in (await self.subscription(way)).splitlines(), way
        assert await self.userinfo() == (down, up)
        assert (await self.top())[OWNER] == down + up


WAYS = ("open", "cancel", "fingerprint")


def account_line(down: int, up: int) -> str:
    return t("traffic_all_time", total=f"{down + up} B", down=f"{down} B", up=f"{up} B")


@pytest.fixture
async def account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[_Account]:
    """An owner with a subscription (one of its keys has traffic), a key of its own, a key left in
    status='deleted' and a deleted one in the archive."""

    async def private(*_: object, **__: object) -> bool:
        return True

    for module in ("callbacks", "key_bundles", "keys"):
        monkeypatch.setattr(f"bot.handlers.{module}.ensure_private_callback", private)
    harness = await _seed(tmp_path)
    client, store = await _client(harness)
    try:
        account = _Account(harness, client)
        children = await harness.bundles.list_keys_of_bundle(harness.bundle_id)
        await _moved(harness.traffic, children[0].id, *IN_BUNDLE)
        await _moved(harness.traffic, await account.add_key("outside"), *OUTSIDE)
        gone = await account.add_key("gone")
        await _moved(harness.traffic, gone, *ARCHIVED)
        await harness.vpn_keys.hard_delete_with_stats(gone, NOW)
        parked = await account.add_key("parked")
        await _moved(harness.traffic, parked, *PARKED)
        await harness.db.conn.execute("UPDATE vpn_keys SET status = ? WHERE id = ?", (VpnKeyStatus.DELETED.value, parked))
        await harness.db.commit()
        yield account
    finally:
        await client.close()
        await store.close()
        await harness.db.close()


async def test_every_place_shows_the_same_bytes(account: _Account) -> None:
    await account.everywhere(*TOTAL)


async def test_a_deleted_key_takes_nothing_away(account: _Account) -> None:
    """Both a key of its own and a key of the subscription: the number stays, everywhere."""
    children = await account.harness.bundles.list_keys_of_bundle(account.harness.bundle_id)
    outside = next(key for key in await account.harness.vpn_keys.list_by_owner(OWNER, limit=50) if key.email_label == "outside")
    for key in (outside, children[0]):
        await account.harness.vpn_keys.mark_revoked(key.id, ADMIN, NOW)
        await account.harness.vpn_keys.hard_delete_with_stats(key.id, NOW)
        await account.everywhere(*TOTAL)


async def test_more_keys_than_a_page_of_the_list(account: _Account) -> None:
    for index in range(11):
        await _moved(account.harness.traffic, await account.add_key(f"key_{index}"), 10, 1)
    listed = (await account.user_card()).partition(t("user_keys_title"))[2].strip().splitlines()
    assert len(listed) == 10, "the card still lists a page of the keys"
    await account.everywhere(TOTAL[0] + 11 * 10, TOTAL[1] + 11)


@pytest.mark.parametrize("way", WAYS)
async def test_the_subscriptions_screen_counts_what_it_has_just_sampled(account: _Account, way: str) -> None:
    """Opening the screen writes fresh counters; the account's line is read after that."""
    account.traffic.fresh = 5
    text = await account.subscription(way)
    assert account_line(TOTAL[0] + 5, TOTAL[1]) in text.splitlines()
    assert f"{t('field_downloaded')}: {IN_BUNDLE[0] + 5} B" in text


@pytest.mark.parametrize("way", WAYS)
async def test_an_admin_sees_the_traffic_of_the_owner(account: _Account, way: str) -> None:
    await _moved(account.harness.traffic, await account.add_key("admins", owner=ADMIN), 111, 11)
    text = await account.subscription(way, actor=ADMIN)
    assert account_line(*TOTAL) in text.splitlines() and account_line(111, 11) not in text
    assert (await account.top())[ADMIN] == 122


@pytest.mark.parametrize("way", WAYS)
async def test_without_the_right_to_see_it_the_screen_opens_without_the_line(account: _Account, way: str) -> None:
    async def denied(*_: object) -> OwnerTrafficTotals:
        raise AccessDenied("no", key="err_foreign_keys_view")

    account.services.vpn_keys.traffic_summary_for_actor = denied
    text = await account.subscription(way)
    assert t("traffic_all_time_note") not in text and t("bundle_stats_total") not in text
    assert t("bundle_stats_total_alone") in text and f"{t('field_downloaded')}: {IN_BUNDLE[0]} B" in text


async def test_the_dashboards_top_prints_that_number(account: _Account) -> None:
    dashboard = DashboardRepository(account.harness.db)
    snap: Any = SimpleNamespace(
        traffic=await dashboard.traffic_totals(), traffic_windows=await dashboard.traffic_windows(0),
        top_users=await dashboard.top_users_by_traffic())
    assert dashboard_traffic_lines(snap)[-1] == f"    @user{OWNER} {sum(TOTAL)} B"
    assert snap.traffic.total_bytes == sum(TOTAL), "the only account that has moved anything"
