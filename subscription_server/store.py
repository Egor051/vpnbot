
import asyncio
import logging
import os
from contextlib import suppress
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import aiosqlite

from db.database import Database
from hy2_auth.store import readonly_uri
from models.dto import KeyBundle, OwnerTrafficTotals, UserLimits, VpnKey
from models.enums import KeyBundleStatus, VpnKeyStatus
from repositories.key_bundles import KeyBundleRepository
from repositories.failover import FailoverRepository
from repositories.key_templates import KeyTemplateRepository
from repositories.key_types import KeyTypeRepository
from repositories.relays import RelayRepository
from repositories.routing_profiles import RoutingRepository
from repositories.user_limits import UserLimitsRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.display_zone import META_KEY, load_zone
from services.geo_serving import META_OWN, OwnCategory, names_own, read_own
from services.key_templates import BundleTemplate, Placeholder
from services.key_types import NO_TYPES, KeyTypes
from services.relay import EMPTY_RELAYS, RelaySnapshot
from services.routing_profiles import DEFAULT_ROUTING, RoutingView
from services.subscription_info import META_INFO, NO_INFO, SubscriptionInfo, read_info

logger = logging.getLogger(__name__)


class BundleStoreUnavailable(RuntimeError):
    """The backing DB could not be read (locked, corrupt, missing, replaced).

    Distinct from "no such token": the caller answers 404 either way, but this is
    an infrastructure fault worth logging loudly and counting, whereas an unknown
    token is the routine path and must stay quiet (an endpoint reachable from the
    internet would otherwise let anyone flood the log with guesses).
    """


class ReadOnlyDatabase(Database):
    """A :class:`~db.database.Database` that can only ever read.

    The point of subclassing instead of hand-writing SQL (which is what
    ``hy2_auth`` does) is that the ordinary repositories run unchanged on top of
    it: the endpoint sees exactly the rows, column mapping and enum decoding the
    rest of the codebase sees, while the connection itself makes a write
    impossible rather than merely unlikely — SQLite raises ``readonly`` on any
    attempt, even a future repository method that forgets it is on this path.

    Opening with ``mode=ro`` never creates the file, so a missing ``vpn.db``
    surfaces as a startup/read error instead of an empty database that would
    answer 404 to every legitimate subscription.
    """

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self._file_id: tuple[int, int] | None = None

    @property
    def uri(self) -> str:
        # Percent-encoded: a `?`, `#` or `%` in DB_PATH must not drop `mode=ro` or
        # open another file (hy2_auth.store.readonly_uri, audit Z10-005).
        return readonly_uri(self.path)

    async def connect(self) -> None:
        await self._open_readonly()

    async def close(self) -> None:
        """Close the connection — no WAL checkpoint: a ``mode=ro`` connection cannot
        write the database file, so ``Database.close``'s checkpoint only failed."""
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await conn.close()

    async def _open_readonly(self) -> None:
        conn = await aiosqlite.connect(self.uri, uri=True)
        try:
            conn.row_factory = aiosqlite.Row
            # The bot is the live writer and keeps the DB in WAL mode: a read that
            # lands during a commit/checkpoint must wait briefly rather than fail.
            await conn.execute("PRAGMA busy_timeout = 5000")
        except BaseException:
            with suppress(Exception):
                await conn.close()
            raise
        self._conn = conn
        self._file_id = self._current_file_id()

    def _current_file_id(self) -> tuple[int, int] | None:
        try:
            st = os.stat(self.path)
        except OSError:
            return None
        return (st.st_dev, st.st_ino)

    async def ensure_fresh(self) -> None:
        """Reopen the connection if ``vpn.db`` was swapped on disk (restore/rename).

        The open connection pins an inode, so without this an operator restoring
        the database by atomic rename would leave the endpoint serving from the
        old, deleted inode — handing out links for bundles that were revoked in
        the restored file. Same guarantee ``hy2_auth`` makes for handshakes.

        Without a connection (a reopen that failed) every read opens again,
        whatever the inode — the fixed file may get the freed inode number of the
        one that failed — and a missing file fails that open with an
        ``aiosqlite``/OS error, which the callers turn into
        :class:`BundleStoreUnavailable`. (audit Z10-006)
        """
        current = self._current_file_id()
        if self._conn is not None and (current is None or current == self._file_id):
            return
        if self._conn is not None:
            logger.warning("subscription: vpn.db was replaced on disk (inode changed) — reopening read-only")
            with suppress(Exception):
                await self._conn.close()
            self._conn = None
        await self._open_readonly()


@dataclass(frozen=True, slots=True)
class BundleView:
    """One active bundle plus everything the response is built from.

    ``keys`` holds only ACTIVE children, in creation order, so a child revoked on
    its own simply disappears from the subscription on the next fetch. The response
    is served in the composition seam's order, which ``render_links`` sorts into —
    creation order is only how they come out of the database.
    """

    bundle: KeyBundle
    keys: tuple[VpnKey, ...]
    # The OWNER's traffic of all time, not this bundle's children — the very figure
    # the personal cabinet, the user card, this subscription's screen in the bot and
    # the dashboard's top show (repositories/traffic_scope.py). This used to be an
    # independent definition: the children of this bundle, and only those a poll had
    # confirmed. So one account had three different traffic figures — cabinet,
    # dashboard, and whatever a VPN client showed from this header.
    #
    # Deleted keys count: the number a client app prints is read as "what this
    # account has used". Summing only the keys that exist (#285) made the client's
    # counter go DOWN with every deleted key — traffic that happened does not
    # un-happen. The archive-vs-deleted-row double-count guard lives in that query,
    # not here.
    #
    # None when nothing has ever been measured for the owner: the header claims
    # no counter it does not have.
    traffic: OwnerTrafficTotals | None
    # The ``relays`` table as it stands at this request — read in the same locked
    # pass as the bundle, so a relay the admin just switched off, re-pointed or
    # deleted is served that way on the very next fetch, with no restart. Defaults
    # to "no relays" (every relay child skipped) for callers that build a view by
    # hand.
    relays: RelaySnapshot = EMPTY_RELAYS
    # The «fallback-url в подписке» switch (schema_meta, off by default): the response then
    # carries ``fallback-url`` pointing at the spare server.
    fallback_url: bool = False
    # The internal relay's name of the second update URL (docs/failover.md), "" for none.
    # Goes before the spare server's: it is the way in from Russia.
    backup_host: str = ""
    # The names this server's certificate covers; None: not known (services/cert_coverage.py).
    cert_names: tuple[str, ...] | None = None
    # The bundle's subscription template (docs/key-templates.md) and the admin's
    # placeholders, read in the same pass: the order and the names of the members.
    # None (a view built by hand) serves exactly as before templates.
    template: BundleTemplate | None = None
    placeholders: tuple[Placeholder, ...] = ()
    # The admin's own key types (docs/key-types.md), read in the same pass and only when a key of
    # the bundle was issued with one.
    types: KeyTypes = NO_TYPES
    # The routing rules for the ``routing`` header (docs/routing.md); None while they have never been
    # switched on: the response is then exactly what it was before them.
    routing: RoutingView | None = None
    # The geo categories of the admin's own, read only for whole configs whose rules name one.
    own_categories: Mapping[str, OwnCategory] = field(default_factory=dict)
    # The children that are suspended, when none is active (docs/access-limits.md): the subscription
    # says why instead of giving links.
    stopped: tuple[VpnKey, ...] = ()
    # The owner's, for a reason said instead of links; None: the bot's.
    language: str | None = None
    # The owner's pause, traffic quota and device limit; None: they have none of their own.
    limits: UserLimits | None = None
    # Whose devices take the owner's places (docs/devices.md): their ACTIVE subscriptions, and how many
    # ACTIVE single keys take one each.
    owner_bundles: frozenset[int] = frozenset()
    single_keys: int = 0
    # The support, the announcement and whether the apps are given the page.
    info: SubscriptionInfo = NO_INFO

    @property
    def auto(self) -> bool:
        """The template gives «⚡️ Авто» to the apps that can have it (docs/subscription.md)."""
        return self.template is not None and self.template.auto

    @property
    def expires_at(self) -> str | None:
        """The earliest expiry among the active children (of a stopped subscription: the suspended
        ones), or None if unlimited.

        Children of a bundle are created with one shared ``expires_at``; taking
        the earliest is the truthful answer if that ever stops holding, because
        that is when the subscription starts losing protocols. Earliest by the
        instant, not by the string: two offsets (``+03:00`` / ``Z``) do not sort
        as text (audit Z10-021); an unparseable value sorts last.
        """
        stamps = [key.expires_at for key in self.keys or self.stopped if key.expires_at]
        return min(stamps, key=_expiry_sort_key) if stamps else None


def _expiry_sort_key(value: str) -> tuple[int, float, str]:
    """Order ISO expiries by the instant (naive = UTC), unparseable ones last."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return (1, 0.0, value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (0, parsed.timestamp(), value)


class ReadOnlyBundleStore:
    """Live, read-only view of subscription bundles, read through the repositories.

    There is NO cache: every request re-reads the bundle row, its children and the
    (tiny) ``relays`` table, so a revoke, a token rotation, a delete or a relay
    edited in the admin panel takes effect on the very next fetch without
    restarting anything — the property the whole "endpoint reads the live DB"
    design exists to guarantee.
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db = ReadOnlyDatabase(Path(db_path))
        self._bundles = KeyBundleRepository(self._db)
        self._vpn_keys = VpnKeyRepository(self._db)
        self._relays = RelayRepository(self._db)
        self._failover = FailoverRepository(self._db)
        self._templates = KeyTemplateRepository(self._db)
        self._types = KeyTypeRepository(self._db)
        self._routing = RoutingRepository(self._db)
        self._limits = UserLimitsRepository(self._db)
        self._users = UserRepository(self._db)
        # The display zone as it is stored; None: not asked for yet.
        self._zone: str | None = None
        self._lock = asyncio.Lock()
        self._infra_failures = 0

    @property
    def uri(self) -> str:
        return self._db.uri

    @property
    def infra_failures(self) -> int:
        """Live reads that failed with an infrastructure error (a lightweight metric)."""
        return self._infra_failures

    async def connect(self) -> None:
        await self._db.connect()

    async def close(self) -> None:
        await self._db.close()

    async def load_active_bundle(self, token: str, *, whole: bool = False) -> BundleView | None:
        """Return the ACTIVE bundle addressed by *token*, or None.

        None covers every "you get a 404" case without distinguishing them —
        unknown token, revoked bundle, deleted bundle, a bundle mid-transition —
        so the response cannot be used to confirm that a token ever existed.

        *whole*: the app asked for whole configs (subscription_server/xray_config.py), whether the template
        gives them by itself or not.

        Raises :class:`BundleStoreUnavailable` if the database read itself fails.
        """
        async with self._lock:
            try:
                await self._db.ensure_fresh()
                bundle = await self._bundles.get_by_token(token)
                if bundle is None or bundle.status is not KeyBundleStatus.ACTIVE:
                    return None
                children = await self._bundles.list_keys_of_bundle(bundle.id)
                active = tuple(key for key in children if key.status is VpnKeyStatus.ACTIVE)
                stopped = () if active else tuple(key for key in children if key.status is VpnKeyStatus.SUSPENDED)
                owner = await self._users.get_by_id(bundle.user_id)
                limits = await self._limits.get(bundle.user_id)
                owner_bundles = frozenset(await self._bundles.active_owners(bundle.user_id))
                single_keys = await self._vpn_keys.count_active_single(bundle.user_id)
                await self._follow_zone()
                totals = await self._vpn_keys.sum_traffic_for_owner(bundle.user_id)
                relays = RelaySnapshot.of(
                    await self._relays.list_all(), direct_host=await self._relays.direct_host(),
                    main=await self._relays.main_policy(), failover=await self._relays.failover(),
                )
                fallback_url = await self._failover.sub_fallback_url()
                backup_host = await self._failover.sub_backup_host()
                cert_names = await self._failover.cert_names()
                template = await self._templates.get(bundle.template_id) if bundle.template_id is not None else None
                types = await self._types.snapshot() if any(key.own_type for key in active) else NO_TYPES
                named = (template is not None and template.named) or any(own.name_template for own in types.items)
                placeholders = await self._templates.placeholders() if named else ()
                routing = await self._routing.view(template.routing if template is not None else DEFAULT_ROUTING)
                rules = routing.profile if routing is not None and (whole or (template is not None and template.auto)) else None
                own = read_own(await self._db.get_meta(META_OWN)) if rules is not None and names_own(rules.data) else {}
                info = read_info(await self._db.get_meta(META_INFO))
            except (aiosqlite.Error, OSError, ValueError) as exc:
                self._infra_failures += 1
                logger.error(
                    "subscription: live DB read failed (infra failure #%d) — failing closed: %s",
                    self._infra_failures,
                    exc,
                )
                raise BundleStoreUnavailable(str(exc)) from exc
        # A measured zero is a real answer and is reported as one; an owner with
        # no traffic rows at all still yields no counter rather than a fabricated
        # zero, which is the property the header had before and keeps.
        return BundleView(
            bundle=bundle,
            keys=active,
            traffic=totals if totals.measured else None,
            relays=relays,
            fallback_url=fallback_url,
            backup_host=backup_host,
            cert_names=cert_names,
            template=template,
            placeholders=placeholders,
            types=types,
            routing=routing,
            own_categories=own,
            stopped=stopped,
            language=owner.language if owner is not None else None,
            limits=limits,
            owner_bundles=owner_bundles,
            single_keys=single_keys,
            info=info,
        )

    async def _follow_zone(self) -> None:
        """The days this process names, and the midnight a quota starts anew at, are of the bot's zone
        (docs/timezone.md): a change made in the bot is seen here at the next request."""
        stored = await self._db.get_meta(META_KEY) or ""
        if stored != self._zone:
            await load_zone(self._db)
            self._zone = stored

    async def active_tokens(self, limit: int) -> list[str]:
        """The tokens :meth:`load_active_bundle` finds a bundle for, the newest *limit* of them.

        Raises :class:`BundleStoreUnavailable` if the database read itself fails.
        """
        async with self._lock:
            try:
                await self._db.ensure_fresh()
                return await self._bundles.active_tokens(limit)
            except (aiosqlite.Error, OSError, ValueError) as exc:
                self._infra_failures += 1
                logger.error(
                    "subscription: live DB read of the active tokens failed (infra failure #%d): %s",
                    self._infra_failures,
                    exc,
                )
                raise BundleStoreUnavailable(str(exc)) from exc

    async def load_relays(self) -> RelaySnapshot:
        """The ``relays`` table as it stands now (``POST /relay/ssh-probe`` reads it).

        Read live like everything else here: a relay added, switched off or deleted
        in the admin panel is answered that way on the very next probe.

        Raises :class:`BundleStoreUnavailable` if the database read itself fails.
        """
        async with self._lock:
            try:
                await self._db.ensure_fresh()
                relays = RelaySnapshot.of(
                    await self._relays.list_all(), direct_host=await self._relays.direct_host(),
                    failover=await self._relays.failover(),
                )
            except (aiosqlite.Error, OSError, ValueError) as exc:
                self._infra_failures += 1
                logger.error(
                    "subscription: live DB read of relays failed (infra failure #%d) — failing closed: %s",
                    self._infra_failures,
                    exc,
                )
                raise BundleStoreUnavailable(str(exc)) from exc
        return relays

    async def healthcheck(self) -> bool:
        """Probe the DB with a trivial live read; False when it cannot be read."""
        async with self._lock:
            try:
                await self._db.ensure_fresh()
                await self._db.conn.execute("SELECT 1 FROM key_bundles LIMIT 1")
            except (aiosqlite.Error, OSError) as exc:
                self._infra_failures += 1
                logger.error(
                    "subscription: healthcheck read failed (infra failure #%d): %s",
                    self._infra_failures,
                    exc,
                )
                return False
        return True
