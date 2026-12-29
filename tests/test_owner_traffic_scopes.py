"""An account has one traffic figure: all time, deleted keys included, every byte once.

The screens used to answer different questions — the cabinet summed the keys a user
still has, the dashboard every key plus the deleted-key archive — and later the cabinet
printed both answers. There is one query behind every figure now
(:mod:`repositories.traffic_scope`) and nothing to choose. The screens themselves, side
by side with the header of the subscription endpoint: tests/test_account_traffic.py.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from bot.formatters import owner_traffic_lines, user_card_text
from db.database import Database
from i18n import use_locale
from models.dto import OwnerTrafficTotals, TelegramUserProfile, User
from models.enums import UserRole, VpnKeyStatus, VpnKeyType
from repositories.dashboard import DashboardRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.vpn_keys import VpnKeyQueryService


class _Users:
    """Minimal UserService stand-in: everyone is an approved user of themselves."""

    def __init__(self, role: UserRole = UserRole.APPROVED_USER) -> None:
        self._role = role

    async def require_approved_or_admin(self, user_id: int) -> object:
        return SimpleNamespace(telegram_user_id=user_id, role=self._role)


async def _key_with_traffic(
    repo: VpnKeyRepository,
    db: Database,
    *,
    owner: int,
    uuid: str,
    label: str,
    down: int,
    up: int,
    key_type: VpnKeyType = VpnKeyType.XRAY,
) -> int:
    key = await repo.create_pending(
        owner_user_id=owner,
        username="user",
        key_type=key_type,
        note=None,
        payload={},
        public_payload={},
        created_by=owner,
        now="now",
        uuid=uuid,
        email_label=label,
    )
    await db.conn.execute(
        "INSERT INTO vpn_key_traffic_stats (key_id, downloaded_bytes, uploaded_bytes) VALUES (?, ?, ?)",
        (key.id, down, up),
    )
    await db.commit()
    return key.id


async def _fixture(tmp_path: Path) -> tuple[Database, VpnKeyRepository]:
    """An owner with an active key, a status='deleted' key and an archive row.

    Active:   1000 ↓ / 400 ↑
    Deleted:  70 ↓ / 30 ↑   — a vpn_keys row parked in status='deleted'
    Archived: 500 ↓ / 100 ↑ — a key that no longer exists at all
    """
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    await UserRepository(db).upsert_profile(
        TelegramUserProfile(100, "user", "User"), UserRole.APPROVED_USER, "now"
    )
    repo = VpnKeyRepository(db)

    await _key_with_traffic(
        repo, db, owner=100, uuid="00000000-0000-4000-8000-000000000001",
        label="active", down=1000, up=400,
    )
    doomed = await _key_with_traffic(
        repo, db, owner=100, uuid="00000000-0000-4000-8000-000000000002",
        label="doomed", down=500, up=100, key_type=VpnKeyType.AWG,
    )
    await repo.hard_delete_with_stats(doomed, "2026-01-01T00:00:00+00:00")

    # A key left in status='deleted' WITH a stats row — the state the anti
    # double-count guard exists for. No figure may count it.
    soft = await _key_with_traffic(
        repo, db, owner=100, uuid="00000000-0000-4000-8000-000000000003",
        label="soft-deleted", down=70, up=30,
    )
    await db.conn.execute(
        "UPDATE vpn_keys SET status = ? WHERE id = ?", (VpnKeyStatus.DELETED.value, soft)
    )
    await db.commit()
    return db, repo


# What the fixture's owner has moved: the active key and the archived one. The key parked in
# status='deleted' (70 ↓ / 30 ↑) is in neither.
ACTIVE = (1000, 400)
ARCHIVED = (500, 100)
ALL_TIME = (ACTIVE[0] + ARCHIVED[0], ACTIVE[1] + ARCHIVED[1])


def test_the_total_is_the_live_keys_plus_the_archive(tmp_path: Path) -> None:
    async def run() -> None:
        db, repo = await _fixture(tmp_path)
        try:
            totals = await repo.sum_traffic_for_owner(100)
            assert (totals.downloaded_bytes, totals.uploaded_bytes) == ALL_TIME == (1500, 500)
            # Two rows fed it — the active key and the archived one. That count is what lets
            # the subscription header tell a real zero from an absence.
            assert totals.measured_keys == 2
            assert await repo.sum_traffic_for_owner(999) == OwnerTrafficTotals(0, 0, measured_keys=0)
        finally:
            await db.close()

    asyncio.run(run())


def test_a_key_both_archived_and_parked_as_deleted_is_counted_once(tmp_path: Path) -> None:
    """The guard itself: the archive holds the key's bytes and its row is still there with
    status='deleted'. The owner's sum, the dashboard's total and its top count them once."""

    async def run() -> None:
        db, repo = await _fixture(tmp_path)
        try:
            dash = DashboardRepository(db)
            cursor = await db.conn.execute("SELECT id FROM vpn_keys WHERE status = ?", (VpnKeyStatus.DELETED.value,))
            (soft,) = [int(row["id"]) for row in await cursor.fetchall()]
            await db.conn.execute(
                "INSERT INTO deleted_key_traffic_archive "
                "(key_id, owner_user_id, key_type, downloaded_bytes, uploaded_bytes, deleted_at) "
                "VALUES (?, 100, 'xray', 70, 30, '2026-01-02T00:00:00+00:00')",
                (soft,),
            )
            await db.commit()

            totals = await repo.sum_traffic_for_owner(100)
            assert (totals.downloaded_bytes, totals.uploaded_bytes) == (ALL_TIME[0] + 70, ALL_TIME[1] + 30)
            assert (await dash.traffic_totals()).total_bytes == totals.total_bytes == 2100
            assert [entry.total_bytes for entry in await dash.top_users_by_traffic()] == [2100]
        finally:
            await db.close()

    asyncio.run(run())


def test_the_personal_cabinet_and_the_user_card_take_the_shared_figure(tmp_path: Path) -> None:
    """The cabinet's figure IS the shared query's figure — same code path."""

    async def run() -> None:
        db, repo = await _fixture(tmp_path)
        try:
            service = VpnKeyQueryService(vpn_keys=repo, users=_Users())  # type: ignore[arg-type]
            _x, _a, _h, traffic = await service.personal_summary_for_actor(100)

            assert (traffic.downloaded_bytes, traffic.uploaded_bytes) == ALL_TIME
            # The sum shown is exactly ↓ + ↑.
            assert traffic.total_bytes == 2000
            assert await service.traffic_summary_for_actor(100) == traffic
        finally:
            await db.close()

    asyncio.run(run())


def test_the_account_line_is_one_number_in_the_units_of_a_client_app() -> None:
    gb = 1024**3
    traffic = OwnerTrafficTotals(downloaded_bytes=round(1018.27 * gb), uploaded_bytes=round(130.22 * gb))
    with use_locale("ru"):
        assert owner_traffic_lines(traffic) == [
            "Трафик за всё время: 1148.5 GB (↓ 1018.3 GB · ↑ 130.2 GB)",
            "с учётом удалённых ключей",
        ]
    with use_locale("en"):
        assert owner_traffic_lines(traffic) == [
            "All-time traffic: 1148.5 GB (↓ 1018.3 GB · ↑ 130.2 GB)",
            "including deleted keys",
        ]


def test_the_admin_card_aggregate_is_not_capped_by_the_key_list_page(tmp_path: Path) -> None:
    """11+ keys: the list is paginated, the total is not."""

    async def run() -> None:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        try:
            await db.bootstrap()
            await UserRepository(db).upsert_profile(
                TelegramUserProfile(100, "user", "User"), UserRole.APPROVED_USER, "now"
            )
            await UserRepository(db).upsert_profile(
                TelegramUserProfile(1, "root", "Root"), UserRole.SUPERADMIN, "now"
            )
            repo = VpnKeyRepository(db)
            for index in range(11):
                await _key_with_traffic(
                    repo, db, owner=100,
                    uuid=f"00000000-0000-4000-8000-0000000001{index:02d}",
                    label=f"key-{index}", down=100, up=10,
                )

            service = VpnKeyQueryService(vpn_keys=repo, users=_Users(UserRole.SUPERADMIN))  # type: ignore[arg-type]
            traffic = await service.traffic_summary_for_actor(1, 100)

            # 11 keys, 110 bytes each. The old code summed the ten keys the card lists.
            assert traffic.total_bytes == 11 * 110
            listed = await service.list_for_actor(1, owner_user_id=100, limit=10)
            assert len(listed) == 10, "the displayed list is still capped"
            user = User(100, "user", "User", UserRole.APPROVED_USER, "now", "now", None)
            card = user_card_text(user, listed, viewer_user_id=1, traffic=traffic).splitlines()
            assert owner_traffic_lines(OwnerTrafficTotals(11 * 100, 11 * 10))[0] in card
        finally:
            await db.close()

    asyncio.run(run())


def test_dashboard_totals_and_top_run_the_same_query_as_the_cabinet(tmp_path: Path) -> None:
    async def run() -> None:
        db, repo = await _fixture(tmp_path)
        try:
            dash = DashboardRepository(db)

            top = await dash.top_users_by_traffic(limit=5)
            owner = await repo.sum_traffic_for_owner(100)
            assert [(entry.user_id, entry.total_bytes) for entry in top] == [(100, owner.total_bytes)]
            assert owner.total_bytes == sum(ALL_TIME)

            totals = await dash.traffic_totals()
            # Same dataset for the sum and the average: 1400 (live xray) + 600
            # (archived awg) over two rows.
            assert totals.total_bytes == 2000
            assert totals.xray_bytes == 1400
            assert totals.awg_bytes == 600
            assert totals.avg_per_key_bytes == 1000
            assert totals.avg_per_key_bytes * 2 == totals.total_bytes
        finally:
            await db.close()

    asyncio.run(run())
