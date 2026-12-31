
import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace

from adapters.awg_config import AwgConfigAdapter
from adapters.hysteria_stats import HysteriaStatsAdapter
from adapters.xray_stats import XrayStatsAdapter
from i18n import t
from models.dto import KeyTrafficStatsView, TrafficStats, VpnKey
from models.enums import UserRole, VpnKeyStatus, VpnKeyType
from repositories.traffic_stats import (
    TRAFFIC_HOURLY_RETENTION_DAYS,
    HourlyTrafficDelta,
    TrafficStatsRepository,
    hour_utc_from_iso,
)
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.errors import AccessDenied, NotFound
from services.service_text import say
from services.users import UserService

logger = logging.getLogger(__name__)
# The keys whose peer, client or session may still exist: they can move traffic. A suspended key is
# among them: the last minute before the stop and a connection that outlives it are used traffic too.
_MAY_MOVE_TRAFFIC = {
    VpnKeyStatus.ACTIVE,
    VpnKeyStatus.SUSPENDED,
    VpnKeyStatus.PENDING_REVOKE,
    VpnKeyStatus.APPLY_FAILED,
    VpnKeyStatus.PENDING_DELETE,
    VpnKeyStatus.DELETE_FAILED,
}
# An open connection can outlive its key. So a key that was taken away is polled on until its counter has
# stood still for so many hours; so many keys at most, the latest ones. Xray hands TLS 1.3 inside XTLS Vision to
# the kernel (proxy.CopyRawConnIfExist) and looks once in 24 hours whether anything went up since: a silent
# connection may last 48 hours, and up to v26.11.9 all it has sent down is added when it closes. The hour more is
# for whole hours being compared.
_GONE_HOURS = 49
_GONE_KEYS = 1000
# Between two polls of Hysteria2 at the least: keys can go by the dozen.
_SOON_SECONDS = 1
PUBLIC_BACKEND_STATS_ERROR = "Не удалось получить данные от backend"
_AWG_NO_KEY = "У AWG-ключа нет public key для сопоставления статистики"
_AWG_NOT_RUNNING = "AWG peer не найден в выводе transfer"
_XRAY_NO_LABEL = "У Xray-ключа нет email/label для сопоставления статистики"
_HY2_NO_LABEL = "У Hysteria2-ключа нет label для сопоставления статистики"
_HY2_SOURCE = "hysteria2 trafficStats"
# The reasons as they are stored in the database (traffic_stats.unavailable_reason) → what
# the reader sees (:func:`reason_said`).
_REASON_KEYS = {
    PUBLIC_BACKEND_STATS_ERROR: "stats_err_backend",
    _AWG_NO_KEY: "stats_err_awg_no_key",
    _AWG_NOT_RUNNING: "stats_err_awg_not_running",
    _XRAY_NO_LABEL: "stats_err_xray_no_label",
    _HY2_NO_LABEL: "stats_err_hy2_no_label",
}


def reason_said(reason: str) -> str:
    """A stored reason in the reader's language."""
    key = _REASON_KEYS.get(reason)
    return t(key) if key else say(reason)


@dataclass(slots=True)
class _Gone:
    """A key that was taken away: whose counter it is, what is counted so far (the database forgets
    that with the key) and the hour of the last byte."""

    key: VpnKey
    stats: TrafficStats
    hour_utc: int


class TrafficStatsService:
    def __init__(
        self,
        *,
        stats: TrafficStatsRepository,
        vpn_keys: VpnKeyRepository,
        users_repo: UserRepository,
        users: UserService,
        awg: AwgConfigAdapter,
        xray: XrayStatsAdapter,
        hysteria: HysteriaStatsAdapter | None = None,
    ) -> None:
        self.stats = stats
        self.vpn_keys = vpn_keys
        self.users_repo = users_repo
        self.users = users
        self.awg = awg
        self.xray = xray
        # None when the Hysteria2 Traffic Stats API is not configured; hy2 keys
        # then surface as "stats unavailable" instead of accumulating counters.
        self.hysteria = hysteria
        # AccessStateService.begin_periods, which is built after this service: the periods of the
        # traffic quotas that are due begin before the bytes of a poll are added to them.
        self.begin_periods: Callable[[], Awaitable[None]] | None = None
        self._refresh_lock = asyncio.Lock()
        # By key id, the oldest first. A restart of the bot forgets them.
        self._gone: dict[int, _Gone] = {}
        # One of Hysteria2 is new among them: its last bytes are not counted yet.
        self._hysteria_left = asyncio.Event()
        # Hour of the last traffic_hourly retention pass; see prune_hourly_history.
        self._pruned_hour_utc: int | None = None

    async def refresh_for_actor(self, actor_user_id: int, key_id: int) -> KeyTrafficStatsView:
        """Refresh and return traffic stats for a single key the actor may view."""
        actor = await self.users.require_approved_or_admin(actor_user_id)
        key = await self.vpn_keys.get_by_id(key_id)
        if key is None or key.status == VpnKeyStatus.DELETED:
            raise NotFound("Ключ не найден", key="err_key_not_found")
        if actor.role != UserRole.SUPERADMIN and key.owner_user_id != actor_user_id:
            raise AccessDenied("Нельзя смотреть статистику чужого ключа", key="err_foreign_stats_view")
        views = await self.refresh_views([key])
        if not views:
            raise NotFound("Ключ не найден", key="err_key_not_found")
        return views[0]

    async def count_for_superadmin(self, actor_user_id: int) -> int:
        """Return the number of keys that support traffic stats; requires superadmin."""
        await self.users.require_superadmin(actor_user_id)
        return await self.vpn_keys.count_traffic_supported()

    async def list_for_superadmin(self, actor_user_id: int, limit: int = 20, offset: int = 0) -> list[KeyTrafficStatsView]:
        """Return a paginated, refreshed list of traffic stats for all keys; requires superadmin."""
        await self.users.require_superadmin(actor_user_id)
        keys = await self.vpn_keys.list_traffic_supported(limit=limit, offset=offset)
        return await self.refresh_views(keys)

    async def count_leaving(self, key: VpnKey) -> None:
        """*key* is about to be taken away: count what it has moved since the last poll. The counter of
        AmneziaWG goes with the peer.

        The other two keep theirs, and a connection may outlive the key: Xray lets an open one live,
        Hysteria2 ends its sessions one by one. The polls to come count that (:meth:`_poll_gone`). For
        Hysteria2 they count what has moved so far as well, and the next one comes at once: its API may
        take its time to answer, and nobody who takes a key away waits for it.
        """
        stats: TrafficStats | None
        if key.key_type is VpnKeyType.HYSTERIA2:
            stats = await self.stats.get_by_key_id(key.id)
            if stats is None:
                stats = await self.stats.touch_attempt(key_id=key.id, now=self.users.clock.now(), source=_HY2_SOURCE)
        else:
            stats = (await self.refresh_views([key]))[0].stats
        if stats is None or key.key_type is VpnKeyType.AWG:
            return
        self._gone.pop(key.id, None)
        self._gone[key.id] = _Gone(replace(key, uuid=None, payload={}, public_payload={}), stats, self._hour_utc())
        if len(self._gone) > _GONE_KEYS:
            del self._gone[next(iter(self._gone))]
        if key.key_type is VpnKeyType.HYSTERIA2:
            self._hysteria_left.set()

    async def until_next_hysteria_poll(self, interval: float) -> None:
        """*interval* seconds, or less when a key goes whose last bytes the poll has to count
        (:meth:`count_leaving`): a restart of the bot would forget them."""
        soon = min(_SOON_SECONDS, interval)
        await asyncio.sleep(soon)
        with suppress(TimeoutError):
            async with asyncio.timeout(interval - soon):
                await self._hysteria_left.wait()
        self._hysteria_left.clear()  # whoever goes from now on sets it again

    async def refresh_views(self, keys: list[VpnKey], *, gone: VpnKeyType | None = None) -> list[KeyTrafficStatsView]:
        """Sample backend counters for the given keys and return updated stats views.

        *gone*: count the keys of this type that were taken away as well. They get no view.

        Both backends are read non-destructively. AWG (``wg/awg show transfer``)
        counters are idempotent to read, and Xray's stats API is queried with
        ``xray api statsquery`` *without* ``-reset`` (whose Xray default is
        ``false``), so reading one key's counters never zeroes another's. Every
        caller — manual key/admin views and the background loops alike — therefore
        samples live; the loops merely keep the cache warm between manual views so
        the dashboard stays fresh without user interaction.
        """
        owner_ids: set[int] = set()
        key_ids: list[int] = []
        for key in keys:
            owner_ids.add(key.owner_user_id)
            key_ids.append(key.id)
        # Owner info does not affect the monotonicity invariant; fetch it in parallel
        # outside the lock to avoid holding the lock during a DB round-trip.
        owners = await self.users_repo.list_by_ids(sorted(owner_ids))
        # Both AWG and Xray counters are sampled inside the lock so that a stale
        # snapshot from a concurrent refresh can never be committed after a fresher
        # one: doing so would see stored_raw > stale_raw and falsely trigger
        # reset-detection in _next_total, inflating the cumulative total. The lock
        # also serialises the background loops against manual refreshes of the same
        # keys, so concurrent live reads never interleave their commits.
        async with self._refresh_lock:
            asked = set(key_ids)
            followed = [one for one in self._gone.values() if one.key.key_type is gone and one.key.id not in asked]
            polled = [*keys, *(one.key for one in followed)]
            # AWG, Xray and Hysteria2 queries run in parallel to keep the lock time
            # bounded by max(latencies) rather than their sum.
            (
                (awg_transfers, awg_error),
                (xray_stats, xray_error),
                (hysteria_stats, hysteria_error),
            ) = await asyncio.gather(
                self._load_awg_transfers(polled),
                self._load_xray_stats(polled),
                self._load_hysteria_stats(polled),
            )
            views: list[KeyTrafficStatsView] = []
            outlived: dict[int, TrafficStats | None] = {}
            # Coalesce the per-key upserts into a single commit. Each upsert's own
            # commit() is a no-op inside an explicit transaction, so a batch of N
            # keys flushes once instead of issuing N fsyncs (synchronous=FULL).
            async with self.stats.db.transaction():
                if self.begin_periods is not None:
                    await self.begin_periods()
                # Read in here, where nobody deletes a key. One that was deleted while the backends were asked
                # has no row to count into any more: it is one of those that were taken away.
                current_stats = await self.stats.list_by_key_ids([key.id for key in polled])
                deleted = await self.vpn_keys.missing_ids(asked - current_stats.keys())
                followed += [self._gone[key_id] for key_id in sorted(deleted) if key_id in self._gone]
                for key in keys:
                    stats: TrafficStats | None
                    if key.id in deleted:
                        stats = None
                    elif key.key_type == VpnKeyType.AWG:
                        stats = await self._refresh_awg_key(key, current_stats.get(key.id), awg_transfers, awg_error)
                    elif key.key_type == VpnKeyType.XRAY:
                        stats = await self._refresh_xray_key(key, current_stats.get(key.id), xray_stats, xray_error)
                    elif key.key_type == VpnKeyType.HYSTERIA2:
                        stats = await self._refresh_hysteria_key(
                            key, current_stats.get(key.id), hysteria_stats, hysteria_error
                        )
                    else:
                        stats = None
                    views.append(KeyTrafficStatsView(key=key, owner=owners.get(key.owner_user_id), stats=stats))
                if xray_error is None and hysteria_error is None:
                    for one in followed:
                        outlived[one.key.id] = await self._poll_gone(
                            one, current_stats.get(one.key.id), xray_stats, hysteria_stats)
            # Only now: a transaction that was rolled back has counted nothing.
            if self._gone:
                self._note_gone(views, outlived)
        return views

    async def _poll_gone(
        self, gone: _Gone, stored: TrafficStats | None, xray: Mapping[str, int], hysteria: Mapping[str, tuple[int, int]]
    ) -> TrafficStats | None:
        """Count what the connections of a key that was taken away have moved; *stored* None: it is deleted.
        None: the counter is gone, so its core was restarted, and the connections ended with it. A key that
        never had one is polled on: its connection may be open and have moved nothing yet."""
        before = stored or gone.stats
        down: int | None
        up: int | None
        if gone.key.key_type is VpnKeyType.XRAY:
            source = "xray statsquery"
            down, up = (xray.get(f"user>>>{gone.key.email_label}>>>traffic>>>{way}") for way in ("downlink", "uplink"))
        else:
            source = _HY2_SOURCE
            up, down = hysteria.get(str(gone.key.email_label), (None, None))
        if down is None and up is None:
            counted = before.last_raw_downloaded_bytes is not None or before.last_raw_uploaded_bytes is not None
            return None if counted else before
        return await self._store_success(
            key=gone.key, previous=before, raw_downloaded_bytes=down, raw_uploaded_bytes=up, source=source,
            now=self.users.clock.now(), deleted=stored is None,
        )

    def _note_gone(self, views: Sequence[KeyTrafficStatsView], outlived: Mapping[int, TrafficStats | None]) -> None:
        """Remember what this poll has counted of the keys that were taken away, and forget those whose
        connections are over."""
        hour = self._hour_utc()
        for view in views:
            # Not gone yet, or somebody looks at the card of a revoked one.
            if view.stats is not None and (one := self._gone.get(view.key.id)) is not None:
                one.stats = view.stats
        for key_id, stats in outlived.items():
            if (one := self._gone.get(key_id)) is None:
                continue  # a thousand others went meanwhile
            if stats is None:
                del self._gone[key_id]
                continue
            if (stats.downloaded_bytes, stats.uploaded_bytes) != (one.stats.downloaded_bytes, one.stats.uploaded_bytes):
                one.hour_utc = hour
            one.stats = stats
        for key_id in [key_id for key_id, one in self._gone.items() if hour - one.hour_utc >= _GONE_HOURS]:
            del self._gone[key_id]

    def _hour_utc(self) -> int:
        return hour_utc_from_iso(self.users.clock.now())

    async def refresh_all_awg(self) -> None:
        """Refresh traffic stats for all AWG keys whose peer may still exist."""
        after_id: int | None = None
        while True:
            batch = await self.vpn_keys.list_by_type_statuses(
                key_type=VpnKeyType.AWG,
                statuses=_MAY_MOVE_TRAFFIC,
                limit=200,
                after_id=after_id,
            )
            if not batch:
                break
            await self.refresh_views(batch)
            after_id = batch[-1].id

    async def refresh_all_xray(self) -> None:
        """Refresh traffic stats for all Xray keys whose client may still exist.

        ``xray api statsquery`` returns every user's counters in a single call, so
        the whole fleet is paginated out of the DB into one list and handed to a
        single ``refresh_views`` call — one statsquery for all keys rather than one
        per page. The query is non-destructive (no ``-reset``), so manual per-key
        views poll it live too; this loop only keeps the cache warm between them.
        """
        keys: list[VpnKey] = []
        after_id: int | None = None
        while True:
            batch = await self.vpn_keys.list_by_type_statuses(
                key_type=VpnKeyType.XRAY,
                statuses=_MAY_MOVE_TRAFFIC,
                limit=200,
                after_id=after_id,
            )
            if not batch:
                break
            keys.extend(batch)
            after_id = batch[-1].id
        if keys or self._gone:
            await self.refresh_views(keys, gone=VpnKeyType.XRAY)

    async def refresh_all_hysteria(self) -> None:
        """Refresh traffic stats for all Hysteria2 keys whose session may still exist.

        Like Xray, ``GET /traffic`` returns every user's counters in one call, so
        the whole fleet is paginated out of the DB and handed to a single
        ``refresh_views`` call. The read is non-destructive (no ``?clear=1``), so
        manual per-key views poll it live too; this loop only keeps the cache warm.
        A no-op when the Traffic Stats API is not configured.
        """
        if self.hysteria is None:
            return
        keys: list[VpnKey] = []
        after_id: int | None = None
        while True:
            batch = await self.vpn_keys.list_by_type_statuses(
                key_type=VpnKeyType.HYSTERIA2,
                statuses=_MAY_MOVE_TRAFFIC,
                limit=200,
                after_id=after_id,
            )
            if not batch:
                break
            keys.extend(batch)
            after_id = batch[-1].id
        if keys or self._gone:
            await self.refresh_views(keys, gone=VpnKeyType.HYSTERIA2)

    async def prune_hourly_history(self) -> int:
        """Drop ``traffic_hourly`` buckets older than the retention window.

        Called by the background traffic pollers after each pass (bot.app), at
        most once per clock hour: buckets are hourly, so pruning more often finds
        nothing new. All three pollers call it, so retention keeps running as long
        as any of them does. Returns the number of buckets removed.
        """
        current_hour = hour_utc_from_iso(self.users.clock.now())
        if self._pruned_hour_utc == current_hour:
            return 0
        # Claimed before the await, so a second poller arriving meanwhile skips.
        self._pruned_hour_utc = current_hour
        try:
            removed = await self.stats.prune_hourly(
                current_hour_utc=current_hour, retention_days=TRAFFIC_HOURLY_RETENTION_DAYS
            )
        except Exception:
            self._pruned_hour_utc = None
            raise
        if removed:
            logger.info("traffic_hourly retention: removed %d buckets", removed)
        return removed

    async def cached_for_keys(self, keys: list[VpnKey]) -> dict[int, TrafficStats]:
        """Return cached traffic stats for the given keys without refreshing."""
        return await self.stats.list_by_key_ids([key.id for key in keys])

    async def _load_awg_transfers(self, keys: list[VpnKey]) -> tuple[dict[str, tuple[int, int]], str | None]:
        if not any(key.key_type == VpnKeyType.AWG for key in keys):
            return {}, None
        try:
            return await self.awg.list_transfer(), None
        except Exception as exc:
            logger.warning("AWG transfer недоступен: %s", exc, exc_info=True)
            return {}, PUBLIC_BACKEND_STATS_ERROR

    async def _load_xray_stats(self, keys: list[VpnKey]) -> tuple[dict[str, int], str | None]:
        if not any(key.key_type == VpnKeyType.XRAY for key in keys):
            return {}, None
        try:
            return await self.xray.query_all(), None
        except Exception as exc:
            logger.warning("Xray stats API недоступен: %s", exc, exc_info=True)
            return {}, PUBLIC_BACKEND_STATS_ERROR

    async def _load_hysteria_stats(self, keys: list[VpnKey]) -> tuple[dict[str, tuple[int, int]], str | None]:
        if not any(key.key_type == VpnKeyType.HYSTERIA2 for key in keys):
            return {}, None
        if self.hysteria is None:
            return {}, PUBLIC_BACKEND_STATS_ERROR
        try:
            return await self.hysteria.query_all(), None
        except Exception as exc:
            logger.warning("Hysteria2 stats API недоступен: %s", exc, exc_info=True)
            return {}, PUBLIC_BACKEND_STATS_ERROR

    async def _refresh_awg_key(
        self,
        key: VpnKey,
        previous: TrafficStats | None,
        transfers: dict[str, tuple[int, int]],
        load_error: str | None,
    ) -> TrafficStats:
        now = self.users.clock.now()
        if load_error:
            return await self.stats.upsert_unavailable(key_id=key.id, reason=load_error, now=now, source="awg/wg transfer")
        if not key.public_key:
            return await self.stats.upsert_unavailable(
                key_id=key.id,
                reason=_AWG_NO_KEY,
                now=now,
                source="awg/wg transfer",
            )
        raw = transfers.get(key.public_key)
        if raw is None and key.status is VpnKeyStatus.SUSPENDED:
            return await self.stats.touch_attempt(key_id=key.id, now=now, source="awg/wg transfer")
        if raw is None:
            # wg/awg show transfer lists ALL configured peers, even idle ones (0 0).
            # A missing peer means the peer is absent from the runtime (drift or
            # apply failure), not merely idle. Surface this so admins can act.
            # upsert_unavailable preserves the accumulated byte totals in the DB,
            # so historical data is safe and accumulation resumes when the peer
            # reappears.
            return await self.stats.upsert_unavailable(
                key_id=key.id,
                reason=_AWG_NOT_RUNNING,
                now=now,
                source="awg/wg transfer",
            )
        received_bytes, sent_bytes = raw
        return await self._store_success(
            key=key,
            previous=previous,
            raw_downloaded_bytes=sent_bytes,
            raw_uploaded_bytes=received_bytes,
            source="awg/wg transfer",
            now=now,
        )

    async def _refresh_xray_key(
        self,
        key: VpnKey,
        previous: TrafficStats | None,
        raw_stats: dict[str, int],
        load_error: str | None,
    ) -> TrafficStats:
        now = self.users.clock.now()
        if load_error:
            return await self.stats.upsert_unavailable(key_id=key.id, reason=load_error, now=now, source="xray statsquery")
        if not key.email_label:
            return await self.stats.upsert_unavailable(
                key_id=key.id,
                reason=_XRAY_NO_LABEL,
                now=now,
                source="xray statsquery",
            )
        raw_downloaded = raw_stats.get(f"user>>>{key.email_label}>>>traffic>>>downlink")
        raw_uploaded = raw_stats.get(f"user>>>{key.email_label}>>>traffic>>>uplink")
        if raw_downloaded is None and raw_uploaded is None:
            # The API answered — it simply has no counter for this label yet. Xray
            # creates per-user counters lazily, on the first packet, so a key that
            # has not been used (or has not been used since the last xray restart)
            # legitimately has none. That is "no traffic yet", not "backend down":
            # only the attempt timestamp moves, the accumulated totals stay.
            return await self.stats.touch_attempt(key_id=key.id, now=now, source="xray statsquery")
        return await self._store_success(
            key=key,
            previous=previous,
            raw_downloaded_bytes=raw_downloaded,
            raw_uploaded_bytes=raw_uploaded,
            source="xray statsquery",
            now=now,
        )

    async def _refresh_hysteria_key(
        self,
        key: VpnKey,
        previous: TrafficStats | None,
        raw_stats: dict[str, tuple[int, int]],
        load_error: str | None,
    ) -> TrafficStats:
        now = self.users.clock.now()
        source = _HY2_SOURCE
        if load_error:
            return await self.stats.upsert_unavailable(key_id=key.id, reason=load_error, now=now, source=source)
        if not key.email_label:
            return await self.stats.upsert_unavailable(
                key_id=key.id,
                reason=_HY2_NO_LABEL,
                now=now,
                source=source,
            )
        raw = raw_stats.get(key.email_label)
        if raw is None:
            # /traffic only lists ids that have moved data since the server started
            # (or since the last ?clear). A missing id means "no traffic yet", not
            # an error; preserve accumulated totals and resume when it reappears.
            return await self.stats.touch_attempt(key_id=key.id, now=now, source=source)
        uploaded_bytes, downloaded_bytes = raw
        return await self._store_success(
            key=key,
            previous=previous,
            raw_downloaded_bytes=downloaded_bytes,
            raw_uploaded_bytes=uploaded_bytes,
            source=source,
            now=now,
        )

    async def _store_success(
        self,
        *,
        key: VpnKey,
        previous: TrafficStats | None,
        raw_downloaded_bytes: int | None,
        raw_uploaded_bytes: int | None,
        source: str,
        now: str,
        deleted: bool = False,
    ) -> TrafficStats:
        previous_downloaded = previous.downloaded_bytes if previous else 0
        previous_uploaded = previous.uploaded_bytes if previous else 0
        downloaded, stored_raw_downloaded = self._next_total_for_direction(
            previous_downloaded,
            previous.last_raw_downloaded_bytes if previous else None,
            raw_downloaded_bytes,
        )
        uploaded, stored_raw_uploaded = self._next_total_for_direction(
            previous_uploaded,
            previous.last_raw_uploaded_bytes if previous else None,
            raw_uploaded_bytes,
        )
        # The hourly bucket gets exactly what this poll adds to the lifetime
        # totals — new total minus the stored one — so a counter reset or a first
        # sample is booked the same way in both places. upsert_success writes the
        # two together.
        moved = HourlyTrafficDelta(
            protocol=key.key_type.value,
            downloaded_bytes=downloaded - previous_downloaded,
            uploaded_bytes=uploaded - previous_uploaded,
        )
        if deleted:
            await self.stats.add_to_deleted(key_id=key.id, owner_user_id=key.owner_user_id, moved=moved, now=now)
            return TrafficStats(
                key_id=key.id, downloaded_bytes=downloaded, uploaded_bytes=uploaded,
                last_raw_downloaded_bytes=stored_raw_downloaded, last_raw_uploaded_bytes=stored_raw_uploaded,
                last_success_at=now, last_attempt_at=now, available=True, unavailable_reason=None, source=source,
            )
        return await self.stats.upsert_success(
            key_id=key.id,
            downloaded_bytes=downloaded,
            uploaded_bytes=uploaded,
            raw_downloaded_bytes=stored_raw_downloaded,
            raw_uploaded_bytes=stored_raw_uploaded,
            now=now,
            source=source,
            hourly=moved,
        )

    def _next_total_for_direction(
        self,
        previous_total: int,
        previous_raw: int | None,
        current_raw: int | None,
    ) -> tuple[int, int | None]:
        if current_raw is None:
            return previous_total, previous_raw
        return self._next_total(previous_total, previous_raw, current_raw), max(current_raw, 0)

    def _next_total(self, previous_total: int, previous_raw: int | None, current_raw: int) -> int:
        current_raw = max(current_raw, 0)
        if previous_raw is None:
            return max(previous_total, current_raw)
        if current_raw < previous_raw:
            return previous_total + current_raw
        return previous_total + (current_raw - previous_raw)
