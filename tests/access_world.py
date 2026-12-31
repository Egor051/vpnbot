"""The world of docs/access-limits.md for the tests: the real services on a real database, the real
adapters on a real config.json and awg0.conf. Only what runs behind them is played: Xray and its API,
the AmneziaWG interface, the Traffic Stats API of Hysteria2 (as the core does it: one kick ends one
session, at its next traffic) and the Linux users of danted."""

from __future__ import annotations

import base64
import json
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import test_backend_drift_reconciliation as drift
import test_xray_change_clients as xray_files
from test_key_bundle_service import _settings

from adapters.awg_config import AwgConfigAdapter
from adapters.backup import BackupAdapter
from adapters.errors import DanteUserNotFoundError
from adapters.hysteria_stats import HysteriaStatsAdapter, HysteriaStatsUnavailable, label_of
from adapters.ip_allocator import IpAllocator
from db.database import Database
from hy2_auth.store import ReadOnlyKeyStore
from models.dto import KeyBundle, ProxyAccess, ShellResult, TelegramUserProfile, UserLimits, VpnKey
from models.enums import KeyBundleKind, ProxyAccessType, UserRole, VpnKeyType
from repositories.access_state import AccessStateRepository
from repositories.audit_log import AuditLogRepository
from repositories.devices import FILE_NAME, DeviceStore
from repositories.key_bundles import KeyBundleRepository
from repositories.proxy_accesses import ProxyAccessRepository
from repositories.traffic_stats import TrafficStatsRepository
from repositories.user_limits import UserLimitsRepository
from repositories.users import UserRepository
from repositories.vpn_keys import VpnKeyRepository
from services.access_state import AccessStateService
from services.audit import AuditService
from services.awg import AwgService
from services.backend_health import BackendHealth
from services.devices import DeviceService
from services.hysteria import HysteriaService
from services.key_bundles import KeyBundleService
from services.key_expiry import KeyExpiryService
from services.relay import RelayCatalog
from services.socks5 import Socks5Service
from services.traffic_stats import TrafficStatsService
from services.user_locks import UserLockManager
from services.users import UserService
from services.xray import XrayService
from subscription_server.render import SubscriptionRenderError, render_subscription
from subscription_server.store import ReadOnlyBundleStore

NOW = "2026-12-30T12:00:00+00:00"
ADMIN, MOD, ANN, BOB, EVE = 1, 300, 100, 200, 400
MB = 1024 * 1024


class Clock:
    def __init__(self) -> None:
        self.value = NOW

    def now(self) -> str:
        return self.value

    def shift(self, **delta: float) -> str:
        self.value = (datetime.fromisoformat(self.value) + timedelta(**delta)).isoformat()
        return self.value


class XrayHost(xray_files._Host):
    """*down*: Xray does not take a new config."""

    down = False

    async def reload(self, service_name: str) -> ShellResult:
        await super().reload(service_name)
        return ShellResult(("systemctl",), 1 if self.down else 0, "", "xray is down" if self.down else "")

    async def is_active(self, service_name: str) -> ShellResult:
        return ShellResult(("systemctl",), 3 if self.down else 0, "failed" if self.down else "active", "")


class AwgShell(drift._AwgShell):
    """The interface: its peers, and keys as `awg genkey` gives them."""

    def __init__(self) -> None:
        super().__init__()
        self.down = False
        self._generated = 0

    async def run(self, args: list[str], **options: Any) -> ShellResult:
        if self.down and args[:2] != ["awg-quick", "strip"]:
            return ShellResult(tuple(args), 1, "", "Unable to access interface: No such device")
        if args[:1] == ["awg"] and args[1] in ("genkey", "pubkey", "genpsk"):
            self._generated += 1
            return ShellResult(tuple(args), 0, base64.b64encode(self._generated.to_bytes(32, "big")).decode(), "")
        return await super().run(args, **options)


class HysteriaCore(HysteriaStatsAdapter):
    """trafficStats of the core (extras/trafficlogger/http.go), which knows auth ids alone, read by the real
    adapter. A key has its label for one until it is given another secret."""

    def __init__(self) -> None:
        super().__init__(listen="127.0.0.1:9999", secret="secret")
        self.sessions: dict[str, int] = {}
        self.counters: dict[str, tuple[int, int]] = {}
        self.kicks: set[str] = set()
        self.kicked: list[list[str]] = []
        self.down = False

    def _answers(self) -> None:
        if self.down:
            raise HysteriaStatsUnavailable("connection refused")

    async def _get_json(self, path: str) -> Any:
        self._answers()
        if path == "/online":
            return {auth_id: count for auth_id, count in self.sessions.items() if count > 0}
        return {auth_id: {"tx": up, "rx": down} for auth_id, (up, down) in self.counters.items()}

    async def kick(self, auth_ids: list[str]) -> None:
        self._answers()
        if auth_ids:
            self.kicked.append(auth_ids)
        self.kicks.update(auth_ids)

    def move(self, auth_id: str, *, up: int = 0, down: int = 0) -> bool:
        """Traffic of one session of *auth_id*. False: the core has closed that session."""
        if auth_id in self.kicks:
            self.kicks.discard(auth_id)
            self.sessions[auth_id] = max(0, self.sessions.get(auth_id, 0) - 1)
            return False
        was = self.counters.get(auth_id, (0, 0))
        self.counters[auth_id] = (was[0] + up, was[1] + down)
        return True


class LinuxUsers:
    """What scripts/vpn-bot-socks5-user does to the accounts danted asks about."""

    def __init__(self) -> None:
        self.passwords: dict[str, str] = {}
        self.locked: set[str] = set()
        self.down = False
        self.calls: list[str] = []

    def _known(self, call: str, login: str) -> None:
        self.calls.append(call)
        if self.down:
            raise RuntimeError("the helper timed out")
        if login not in self.passwords and call != "create":
            raise DanteUserNotFoundError(login)

    async def exists(self, login: str) -> bool:
        return login in self.passwords

    async def create_user(self, login: str, password: str) -> None:
        self._known("create", login)
        self.passwords[login] = password

    async def set_password(self, login: str, password: str) -> None:
        self._known("set-password", login)
        self.passwords[login] = password
        self.locked.discard(login)  # chpasswd writes the hash anew, without the «!» of passwd -l

    async def lock_user(self, login: str) -> None:
        self._known("lock", login)
        self.locked.add(login)

    async def delete_user(self, login: str) -> None:
        self._known("delete", login)
        del self.passwords[login]

    def lets_in(self, access: ProxyAccess) -> bool:
        login = str(access.payload["login"])
        return login not in self.locked and self.passwords.get(login) == access.payload["password"]


class XrayStats:
    """`xray api statsquery`: a counter lives until Xray is restarted, whatever becomes of the client."""

    def __init__(self) -> None:
        self.counters: dict[str, int] = {}

    async def query_all(self) -> dict[str, int]:
        return dict(self.counters)

    def move(self, label: str, *, up: int = 0, down: int = 0) -> None:
        for direction, moved in (("uplink", up), ("downlink", down)):
            name = f"user>>>{label}>>>traffic>>>{direction}"
            self.counters[name] = self.counters.get(name, 0) + moved


class AwgCounters:
    def __init__(self, shell: AwgShell) -> None:
        self.shell = shell
        self.moved: dict[str, tuple[int, int]] = {}

    async def list_transfer(self) -> dict[str, tuple[int, int]]:
        return {peer: self.moved.get(peer, (0, 0)) for peer in self.shell.runtime}


class Modules:
    async def is_enabled(self, name: str) -> bool:
        return True


class Bot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **_: Any) -> None:
        self.sent.append((chat_id, text))


class World:
    """Built by :meth:`open`. ``ANN``, ``BOB`` and ``EVE`` are approved, ``MOD`` moderates, ``ADMIN`` owns."""

    def __init__(self, tmp_path: Path, db: Database, **settings: object) -> None:
        self.db, self.clock, self.bot = db, Clock(), Bot()
        self.settings = _settings(tmp_path, **{
            "socks5_enabled": True, "socks5_host": "203.0.113.1", "socks5_port": 31337,
            "hysteria2_stats_listen": "127.0.0.1:9999", "hysteria2_stats_secret": "secret", "xray_manage_short_ids": True,
            **settings,
        })
        self.host, self.shell, self.core, self.linux, self.stats = XrayHost(), AwgShell(), HysteriaCore(), LinuxUsers(), XrayStats()
        self.transfers = AwgCounters(self.shell)
        self.config = self.settings.xray_config_path
        xray_files._write_config(self.config)
        self.host._start(self.config)
        drift._write_awg_config(self.settings.awg_config_path)
        clock: Any = self.clock
        self.users_repo, self.vpn_keys = UserRepository(db), VpnKeyRepository(db)
        self.accesses, self.bundles_repo = ProxyAccessRepository(db), KeyBundleRepository(db)
        self.limits, self.traffic = UserLimitsRepository(db), TrafficStatsRepository(db)
        self.locks, self.health, self.relays = UserLockManager(), BackendHealth(), RelayCatalog()
        self.audit = AuditService(AuditLogRepository(db), clock, self.users_repo)
        self.users = UserService(users=self.users_repo, settings=self.settings, clock=clock, audit=self.audit,
                                 user_locks=self.locks)
        self._made = 0
        ids: Any = SimpleNamespace(
            uuid4=lambda: f"00000000-0000-4000-8000-{self._next():012d}", xray_short_id=lambda: f"{self._next():016x}",
            generated_key_name=lambda prefix: f"{prefix}_{self._next():05d}", hysteria2_label=lambda: f"hy2_{self._next():05d}",
        )
        common: dict[str, Any] = {"users": self.users, "settings": self.settings, "clock": clock, "audit": self.audit}
        host: Any = self.host
        modules: Any = Modules()
        mode = self.settings.xray_apply_mode
        self.xray = XrayService(
            vpn_keys=self.vpn_keys, adapter=xray_files._adapter(self.config, host, mode=mode), ids=ids, user_locks=self.locks,
            backend_health=self.health, xhttp_adapter=xray_files._adapter(self.config, host, tag=xray_files.XHTTP_TAG, mode=mode),
            relays=self.relays, modules=modules, **common,
        )
        awg_adapter = AwgConfigAdapter(config_path=self.settings.awg_config_path, interface="awg0", backup=BackupAdapter(clock),
                                       shell=self.shell, persistent_keepalive=25)  # type: ignore[arg-type]
        self.awg = AwgService(
            vpn_keys=self.vpn_keys, adapter=awg_adapter, ids=ids, user_locks=self.locks, backend_health=self.health,
            ip_allocator=IpAllocator(self.vpn_keys, "10.0.0.0/24", "10.0.0.1", awg_config=awg_adapter), modules=modules,
            relays=self.relays, **common,
        )
        core: Any = self.core
        self.hysteria = HysteriaService(vpn_keys=self.vpn_keys, ids=ids, modules=modules, user_locks=self.locks, stats=core,
                                        relays=self.relays, **common)
        linux: Any = self.linux
        self.socks5 = Socks5Service(accesses=self.accesses, adapter=linux, user_locks=self.locks, backend_health=self.health,
                                    **common)
        self.bundles = KeyBundleService(bundles=self.bundles_repo, xray=self.xray, hysteria=self.hysteria, modules=modules,
                                        ids=ids, backend_health=self.health, relays=self.relays, **common)
        self.users.attach_key_management(self.vpn_keys, {
            VpnKeyType.XRAY: lambda actor, key_id: self.xray.revoke_xray_key_system(key_id, actor_user_id=actor, owed=True),
            VpnKeyType.AWG: lambda actor, key_id: self.awg.revoke_awg_key_system(key_id, actor_user_id=actor, owed=True),
            VpnKeyType.HYSTERIA2: lambda actor, key_id: self.hysteria.revoke_hysteria2_key_system(key_id, actor_user_id=actor),
        })
        self.users.attach_proxy_access_management(self.accesses, {ProxyAccessType.SOCKS5: self.socks5.revoke_socks5_proxy_system})
        stats: Any = self.stats
        transfers: Any = self.transfers
        self.polls = TrafficStatsService(stats=self.traffic, vpn_keys=self.vpn_keys, users_repo=self.users_repo, users=self.users,
                                         awg=transfers, xray=stats, hysteria=core)
        self.access = AccessStateService(
            rows=AccessStateRepository(db), limits=self.limits, vpn_keys=self.vpn_keys, accesses=self.accesses,
            bundles=self.bundles_repo, user_locks=self.locks, backends={
                "hysteria2": self.hysteria, "socks5": self.socks5, "awg": self.awg, "xray": self.xray},
            traffic=self.polls, **common,
        )
        for issuer in (self.xray, self.awg, self.hysteria, self.socks5, self.bundles):
            issuer.access = self.access
        self.devices = DeviceService(store=DeviceStore(self.settings.db_path.with_name(FILE_NAME)), limits=self.limits,
                                     bundles=self.bundles_repo, vpn_keys=self.vpn_keys, **common)
        self.xray.devices = self.awg.devices = self.hysteria.devices = self.devices
        self.access.hold_bundles = self.bundles.still
        self.polls.begin_periods = self.access.begin_periods
        self.expiry = self.expiry_job(keep_days=30)

    @classmethod
    async def open(cls, tmp_path: Path, **settings: object) -> World:
        db = Database(tmp_path / "vpn.db")
        await db.connect()
        await db.bootstrap()
        world = cls(tmp_path, db, **settings)
        for user_id, role in ((ADMIN, UserRole.SUPERADMIN), (MOD, UserRole.MODERATOR), (ANN, UserRole.APPROVED_USER),
                              (BOB, UserRole.APPROVED_USER), (EVE, UserRole.APPROVED_USER)):
            await world.users_repo.upsert_profile(world.profile(user_id), role, NOW)
        return world

    def _next(self) -> int:
        self._made += 1
        return self._made

    def expiry_job(self, *, keep_days: int, **options: Any) -> KeyExpiryService:
        bot: Any = self.bot
        clock: Any = self.clock
        return KeyExpiryService(vpn_keys=self.vpn_keys, users=self.users_repo, xray=self.xray, awg=self.awg,
                                hysteria=self.hysteria, audit=self.audit, clock=clock, bot=bot, access_state=self.access,
                                keep_days=keep_days, **options)

    @staticmethod
    def profile(user_id: int) -> TelegramUserProfile:
        return TelegramUserProfile(user_id, f"user{user_id}", "User")

    # ── what people have ──────────────────────────────────────────────────────

    async def xray_key(self, owner: int = ANN, **options: Any) -> VpnKey:
        return (await self.xray.create_xray_key(ADMIN, self.profile(owner), None, **options)).key

    async def awg_key(self, owner: int = ANN, **options: Any) -> VpnKey:
        return (await self.awg.create_awg_key(ADMIN, self.profile(owner), None, **options)).key

    async def hy2_key(self, owner: int = ANN, **options: Any) -> VpnKey:
        return (await self.hysteria.issue(ADMIN, self.profile(owner), None, **options)).key

    async def proxy(self, owner: int = ANN) -> ProxyAccess:
        return await self.socks5.issue_socks5_proxy(owner, self.profile(owner))

    async def bundle(self, owner: int = ANN, **options: Any) -> KeyBundle:
        """VLESS TCP, three profiles of XHTTP and Hysteria2; ``kind=BASIC``: VLESS TCP and Hysteria2."""
        options.setdefault("kind", KeyBundleKind.BASIC)
        return (await self.bundles.create_bundle(ADMIN, self.profile(owner), None, **options)).bundle

    async def everything(self, owner: int = ANN) -> tuple[VpnKey, VpnKey, VpnKey, ProxyAccess]:
        return await self.xray_key(owner), await self.awg_key(owner), await self.hy2_key(owner), await self.proxy(owner)

    # ── what works now ────────────────────────────────────────────────────────

    async def key(self, key_id: int) -> VpnKey:
        key = await self.vpn_keys.get_by_id(key_id)
        assert key is not None
        return key

    async def access_of(self, access_id: int) -> ProxyAccess:
        access = await self.accesses.get_by_id(access_id)
        assert access is not None
        return access

    async def limits_of(self, user_id: int = ANN) -> UserLimits:
        limits = await self.limits.get(user_id)
        assert limits is not None
        return limits

    def clients(self) -> list[dict[str, str]]:
        """The clients in config.json, of both inbounds."""
        inbounds = json.loads(self.config.read_text(encoding="utf-8"))["inbounds"]
        return [client for inbound in inbounds for client in inbound["settings"]["clients"]]

    def short_ids(self) -> list[str]:
        return xray_files._short_ids(self.config)

    async def works(self, key: VpnKey) -> bool:
        """Whether the backend of *key* lets it in: asked of the backend, not of the status."""
        if key.key_type is VpnKeyType.XRAY:
            return key.uuid in {client["id"] for client in self.clients()}
        if key.key_type is VpnKeyType.AWG:
            return key.public_key in self.shell.runtime
        auth_id = await self.auth_id(key)
        return auth_id is not None and label_of(auth_id) == key.email_label

    async def auth_id(self, key: VpnKey) -> str | None:
        """What hy2_auth calls the sessions of this Hysteria2 key; None: it lets nobody in with its secret."""
        store = ReadOnlyKeyStore(self.db.path)
        await store.connect()
        try:
            return await store.match(str(key.payload["secret"]))
        finally:
            await store.close()

    async def all_work(self, keys: Collection[VpnKey], *accesses: ProxyAccess) -> set[bool]:
        """{True}: every one works, {False}: none does."""
        return {await self.works(key) for key in keys} | {self.linux.lets_in(access) for access in accesses}

    async def link(self, key: VpnKey) -> str:
        """The config of *key* as its owner gets it: a link, or the file of AmneziaWG."""
        if key.key_type is VpnKeyType.XRAY:
            return await self.xray.get_xray_key_config_for_owner(key.owner_user_id, key.id, now_unix=1)
        if key.key_type is VpnKeyType.AWG:
            return await self.awg.get_awg_client_config_for_owner(key.owner_user_id, key.id)
        return await self.hysteria.get_config(key.owner_user_id, key.id)

    async def subscription(self, bundle: KeyBundle) -> str | None:
        """What /sub answers; None: 404."""
        store = ReadOnlyBundleStore(self.db.path)
        await store.connect()
        try:
            view = await store.load_active_bundle(bundle.token)
            clock = datetime.fromisoformat(self.clock.value).timestamp
            return None if view is None else render_subscription(view, self.settings, clock=clock).body
        except SubscriptionRenderError:
            return None  # subscription_server/server.py answers 404
        finally:
            await store.close()

    async def poll(self) -> None:
        """One pass of the three traffic pollers."""
        await self.polls.refresh_all_xray()
        await self.polls.refresh_all_awg()
        await self.polls.refresh_all_hysteria()

    async def actions(self, *, since: int = 0) -> list[str]:
        rows = await self.db.conn.execute_fetchall("SELECT action FROM audit_log WHERE id > ? ORDER BY id", (since,))
        return [str(row["action"]) for row in rows]

    async def details(self, action: str) -> dict[str, Any]:
        """The details of the last record of *action*, with who did it as ``actor``."""
        row = await self.db.conn.execute_fetchone(
            "SELECT actor_user_id, details_json FROM audit_log WHERE action = ? ORDER BY id DESC LIMIT 1", (action,))
        assert row is not None, action
        return {**json.loads(str(row["details_json"])), "actor": row["actor_user_id"]}

    def change(self, **settings: Any) -> None:
        """Other parameters for the access service."""
        self.access.settings = replace(self.access.settings, **settings)
