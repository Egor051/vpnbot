"""Retention of finished broadcasts' deliveries and final relay pairings (audit Z01-024)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from db.database import Database
from models.dto import TelegramUserProfile
from models.enums import UserRole
from repositories.announcements import AnnouncementRepository
from repositories.relays import RelayRepository
from repositories.users import UserRepository
from services import retention as retention_module
from services.key_expiry import key_expiry_loop
from services.retention import DataRetentionService

NOW = "2026-06-01T00:00:00+00:00"
OLD = "2026-01-01T00:00:00+00:00"      # > 90 days before NOW
RECENT = "2026-05-20T00:00:00+00:00"   # < 30 days before NOW
MID = "2026-04-15T00:00:00+00:00"      # 47 days: past the pairing window, inside the delivery one


class _Clock:
    def __init__(self, now: str) -> None:
        self.value = now

    def now(self) -> str:
        return self.value


async def _db(tmp_path: Path, users: int = 3) -> Database:
    db = Database(tmp_path / "vpn.db")
    await db.connect()
    await db.bootstrap()
    repo = UserRepository(db)
    for uid in range(1, users + 1):
        await repo.upsert_profile(TelegramUserProfile(uid, f"u{uid}", "U"), UserRole.APPROVED_USER, OLD)
    return db


async def _batch(db: Database, status: str, finished_at: str | None, recipients: list[int]) -> int:
    batch = await AnnouncementRepository(db).create_batch(
        actor_user_id=1, from_chat_id=1, message_id=1, recipient_ids=recipients, now=OLD
    )
    await db.conn.execute(
        "UPDATE announcement_batches SET status = ?, completed_at = ?, updated_at = ? WHERE id = ?",
        (status, finished_at, finished_at or OLD, batch.id),
    )
    await db.commit()
    return batch.id


async def _deliveries(db: Database, batch_id: int) -> int:
    row = await db.conn.execute_fetchone(
        "SELECT COUNT(*) AS n FROM announcement_deliveries WHERE announcement_id = ?", (batch_id,)
    )
    assert row is not None
    return int(row["n"])


async def _pairing(db: Database, name: str, state: str, ended_at: str | None) -> int:
    pairing = await RelayRepository(db).create_pairing(
        kind="new", name=name, token="t", target_host="203.0.113.9", tcp_ports=(443,), udp_ports=(), expires_at=0,
        created_by=1, now=OLD,
    )
    if state != "pending":
        await db.conn.execute(
            "UPDATE relay_pairings SET state = ?, token = '', completed_at = ? WHERE id = ?",
            (state, ended_at, pairing.id),
        )
        await db.commit()
    return pairing.id


def _service(db: Database, clock: _Clock) -> DataRetentionService:
    return DataRetentionService(announcements=AnnouncementRepository(db), relays=RelayRepository(db), clock=clock)


def test_only_old_finished_rows_go(tmp_path: Path) -> None:
    async def run() -> None:
        db = await _db(tmp_path)
        try:
            gone = [await _batch(db, status, OLD, [1, 2, 3]) for status in ("completed", "cancelled", "completed")]
            kept = [
                # A failed broadcast has no completed_at: «Повторить» resumes it from its
                # deliveries, however old (Codex review of PR 403).
                await _batch(db, "failed", None, [1, 2]),
                await _batch(db, "completed", RECENT, [1, 2]),
                await _batch(db, "completed", MID, [1, 2]),       # 47 days: inside the 90-day window
                await _batch(db, "sending", None, [1, 2]),
                await _batch(db, "scheduled", None, [1, 2]),
                await _batch(db, "pending", None, [1, 2]),
            ]
            old_final = [await _pairing(db, f"p{i}", state, OLD) for i, state in enumerate(("completed", "cancelled", "expired"))]
            mid_final = await _pairing(db, "mid", "completed", MID)
            recent_final = await _pairing(db, "recent", "expired", RECENT)
            old_pending = await _pairing(db, "pending", "pending", None)

            removed = await _service(db, _Clock(NOW)).prune_if_due()

            assert removed == {"announcement_deliveries": 9, "relay_pairings": 4}
            assert [await _deliveries(db, b) for b in gone] == [0, 0, 0]
            assert [await _deliveries(db, b) for b in kept] == [2, 2, 2, 2, 2, 2]
            # The batches themselves (with their totals) stay.
            row = await db.conn.execute_fetchone("SELECT COUNT(*) AS n FROM announcement_batches")
            assert row is not None and row["n"] == 9
            relays = RelayRepository(db)
            assert [await relays.get_pairing(p) for p in (*old_final, mid_final)] == [None] * 4
            assert await relays.get_pairing(recent_final) is not None
            assert await relays.get_pairing(old_pending) is not None
        finally:
            await db.close()

    asyncio.run(run())


def test_once_a_day_in_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retention_module, "BATCH_SIZE", 2)
    monkeypatch.setattr(retention_module, "MAX_BATCHES_PER_PASS", 2)

    async def run() -> None:
        db = await _db(tmp_path, users=7)
        try:
            batch = await _batch(db, "completed", OLD, list(range(1, 8)))
            clock = _Clock(NOW)
            service = _service(db, clock)
            assert (await service.prune_if_due() or {})["announcement_deliveries"] == 4  # 2 batches of 2
            assert await service.prune_if_due() is None                                 # same day
            assert await _deliveries(db, batch) == 3
            clock.value = "2026-06-02T00:00:00+00:00"
            assert (await service.prune_if_due() or {})["announcement_deliveries"] == 3
            assert await _deliveries(db, batch) == 0
        finally:
            await db.close()

    asyncio.run(run())


def test_a_failed_pass_is_retried_the_same_day() -> None:
    class _Boom:
        calls = 0

        async def prune_finished_deliveries(self, *, before: str, limit: int = 500) -> int:
            _Boom.calls += 1
            if _Boom.calls == 1:
                raise RuntimeError("database is locked")
            return 0

        async def prune_final_pairings(self, *, before: str, limit: int = 500) -> int:
            return 0

    service = DataRetentionService(announcements=_Boom(), relays=_Boom(), clock=_Clock(NOW))

    async def run() -> None:
        with pytest.raises(RuntimeError):
            await service.prune_if_due()
        assert await service.prune_if_due() == {"announcement_deliveries": 0, "relay_pairings": 0}

    asyncio.run(run())


def test_the_key_expiry_job_runs_the_retention(monkeypatch: pytest.MonkeyPatch) -> None:
    """No loop of its own: the key-expiry job calls it, and its failure never stops the job."""
    calls: list[str] = []

    class _Retention:
        async def prune_if_due(self) -> None:
            calls.append("retention")
            raise RuntimeError("boom")

    class _Expiry:
        retention = _Retention()

        async def notify_expiring_keys(self) -> int:
            calls.append("notify")
            return 0

        async def suspend_expired_keys(self) -> int:
            calls.append("suspend")
            return 0

        async def revoke_expired_keys(self) -> int:
            calls.append("revoke")
            return 0

    async def stop(_seconds: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr("services.key_expiry.asyncio.sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(key_expiry_loop(_Expiry(), 60))  # type: ignore[arg-type]
    assert calls == ["notify", "suspend", "revoke", "retention"]


def test_the_app_wires_the_retention() -> None:
    text = (Path(__file__).resolve().parents[1] / "bot" / "app.py").read_text(encoding="utf-8")
    assert "retention=DataRetentionService(announcements=announcement_repo, relays=relays_repo, clock=clock)" in text
    source = Path(retention_module.__file__).read_text(encoding="utf-8")
    assert 'execute("VACUUM' not in source and "VACUUM;" not in source
