
from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from adapters.clock import ClockProvider
from models.enums import AccessRequestStatus, ProxyAccessStatus, ProxyAccessType
from repositories.access_requests import AccessRequestRepository
from repositories.audit_log import AuditLogRepository
from repositories.dashboard import (
    DashboardRepository,
    KeysSummary,
    TopUserTraffic,
    TrafficTotals,
    TrafficWindows,
)
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.traffic_stats import hour_utc_from_iso
from repositories.trial_requests import TrialKeyRequestRepository
from services.backend_health import BackendHealth, BackendHealthStatus
from services.protocol_modules import ProtocolModulesService
from warp.manager import WarpManager
from utils.formatting import MSK_TZ
from warp.state import WarpState


@dataclass(frozen=True, slots=True)
class DashboardSnapshot:
    # Wall-clock time of the snapshot in the display zone (utils.formatting.MSK_TZ),
    # "HH:MM:SS"; the dashboard text adds the zone label.
    refreshed_at: str

    # Users
    users_by_role: dict[str, int]
    new_users_7d: int
    new_users_30d: int
    users_with_active_keys: int
    pending_access_requests: int
    pending_trial_requests: int

    # Keys
    keys: KeysSummary

    # Traffic
    traffic: TrafficTotals
    traffic_windows: TrafficWindows
    top_users: list[TopUserTraffic]

    # Proxy
    active_socks5: int
    active_mtproto: int
    stuck_proxies: int

    # System
    backend_health: tuple[BackendHealthStatus, ...]
    warp: WarpState
    active_modules: list[str]
    last_backup_at: datetime | None
    db_size_bytes: int

    # Activity
    audit_count_24h: int
    audit_count_7d: int
    recent_audit_entries: list[dict[str, object]]
    announcements_30d: int


def _utc_datetime(iso: str) -> datetime:
    """The clock's ISO-8601 string as an aware UTC datetime."""
    parsed = datetime.fromisoformat(iso)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _db_size_bytes(db_path: Path) -> int:
    """The database on disk: the main file plus its write-ahead log.

    In WAL mode recent writes live in ``<db>-wal`` until a checkpoint, which can
    hold a large share of the data; the main file alone undercounts it.
    """
    total = 0
    for path in (db_path, db_path.with_name(db_path.name + "-wal")):
        try:
            total += os.path.getsize(path)
        except OSError:
            continue
    return total


class DashboardService:
    def __init__(
        self,
        *,
        repo: DashboardRepository,
        access_requests: AccessRequestRepository,
        trial_requests: TrialKeyRequestRepository,
        proxy_accesses: ProxyAccessRepository,
        audit_log: AuditLogRepository,
        backend_health: BackendHealth,
        warp: WarpManager,
        last_backup: Callable[[], Awaitable[datetime | None]],
        modules: ProtocolModulesService,
        clock: ClockProvider,
        db_path: Path,
    ) -> None:
        self._repo = repo
        self._access_requests = access_requests
        self._trial_requests = trial_requests
        self._proxy_accesses = proxy_accesses
        self._audit_log = audit_log
        self._backend_health = backend_health
        self._warp = warp
        # When the one backup (the full snapshot, services/full_backup.py) last went out.
        self._last_backup = last_backup
        self._modules = modules
        self._clock = clock
        self._db_path = db_path

    async def build_snapshot(self) -> DashboardSnapshot:
        # One clock for every cutoff and the "refreshed at" time: the injected
        # one, the same the poller writes the traffic buckets with.
        now_str = self._clock.now()
        now_dt = _utc_datetime(now_str)

        # Cutoffs MUST use the same UTC ISO-8601 format (with the '+00:00' offset,
        # no microseconds) as the timestamps stored in the DB (see adapters/clock.py).
        # A bare "%Y-%m-%dT%H:%M:%S" string has no offset and sorts BEFORE an
        # equivalent stored value, skewing every range comparison below
        # (keys_summary expiry buckets, new-user / audit / announcement counts).
        cutoff_7d_past = (now_dt - timedelta(days=7)).replace(microsecond=0).isoformat()
        cutoff_30d_past = (now_dt - timedelta(days=30)).replace(microsecond=0).isoformat()
        cutoff_24h_past = (now_dt - timedelta(hours=24)).replace(microsecond=0).isoformat()
        cutoff_7d_future = (now_dt + timedelta(days=7)).replace(microsecond=0).isoformat()
        cutoff_30d_future = (now_dt + timedelta(days=30)).replace(microsecond=0).isoformat()

        # Split into groups of ≤6 so mypy can infer exact tuple types from gather overloads.
        (
            (users_by_role, new_7d, new_30d, users_active_keys, pending_access, pending_trial),
            (keys_summary, traffic, top_users, proxy_type_counts, audit_24h, audit_7d),
            (recent_audit, ann_30d, all_modules, last_backup, warp_state, traffic_windows),
        ) = await asyncio.gather(
            asyncio.gather(
                self._repo.count_users_by_role(),
                self._repo.count_new_users_since(cutoff_7d_past),
                self._repo.count_new_users_since(cutoff_30d_past),
                self._repo.count_users_with_active_keys(),
                self._access_requests.count_by_status(AccessRequestStatus.PENDING),
                self._trial_requests.count_pending(),
            ),
            asyncio.gather(
                self._repo.keys_summary(now_str, cutoff_7d_future, cutoff_30d_future),
                self._repo.traffic_totals(),
                self._repo.top_users_by_traffic(limit=5),
                self._proxy_accesses.count_by_type_status(),
                self._repo.count_audit_since(cutoff_24h_past),
                self._repo.count_audit_since(cutoff_7d_past),
            ),
            asyncio.gather(
                self._audit_log.list_recent(limit=5),
                self._repo.count_announcements_since(cutoff_30d_past),
                self._modules.get_all(),
                self._last_backup(),
                self._warp.get_state(),
                # Same clock as the poller that writes the buckets, so "the
                # current hour" means the same bucket on both sides.
                self._repo.traffic_windows(hour_utc_from_iso(now_str)),
            ),
        )

        # Compute proxy counters from the full type→status breakdown so that
        # SOCKS5 failures are included alongside MTProto failures.
        stuck_statuses = {
            ProxyAccessStatus.APPLY_FAILED,
            ProxyAccessStatus.REVOKE_FAILED,
            ProxyAccessStatus.DELETE_FAILED,
        }
        stuck_proxies = sum(
            per_status.get(s, 0)
            for per_status in proxy_type_counts.values()
            for s in stuck_statuses
        )
        active_socks5 = proxy_type_counts.get(ProxyAccessType.SOCKS5, {}).get(
            ProxyAccessStatus.ACTIVE, 0
        )
        active_mtproto = proxy_type_counts.get(ProxyAccessType.MTPROTO, {}).get(
            ProxyAccessStatus.ACTIVE, 0
        )

        db_size = _db_size_bytes(self._db_path)

        active_module_names = [m.name for m in all_modules if m.enabled]

        return DashboardSnapshot(
            refreshed_at=now_dt.astimezone(MSK_TZ).strftime("%H:%M:%S"),
            users_by_role=users_by_role,
            new_users_7d=new_7d,
            new_users_30d=new_30d,
            users_with_active_keys=users_active_keys,
            pending_access_requests=pending_access,
            pending_trial_requests=pending_trial,
            keys=keys_summary,
            traffic=traffic,
            traffic_windows=traffic_windows,
            top_users=top_users,
            active_socks5=active_socks5,
            active_mtproto=active_mtproto,
            stuck_proxies=stuck_proxies,
            backend_health=self._backend_health.snapshot(),
            warp=warp_state,
            active_modules=active_module_names,
            last_backup_at=last_backup,
            db_size_bytes=db_size,
            audit_count_24h=audit_24h,
            audit_count_7d=audit_7d,
            recent_audit_entries=recent_audit,
            announcements_30d=ann_30d,
        )
