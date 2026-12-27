"""The full backup and the restore of a main server — the bot's part (docs/backup-restore.md).

What the root helpers do and what the bot does
    The snapshot (what it holds — THE REGISTRY —, its format) is the root helpers' business
    (scripts/wizard/vpn-bot-wizard-snapshot): root alone reads all of it, root alone lays it
    out. The bot never reads a host file of the registry. It:

    * starts the wizard's ``backup`` run (read-only: the snapshot into the bot's
      RuntimeDirectory, tmpfs), then ENCRYPTS it — Fernet with OFFSITE_BACKUP_ENCRYPTION_KEY,
      the key of every offsite artifact — and sends it: to the superadmin who asked
      («📥 Скачать полный бэкап»), or, scheduled every OFFSITE_BACKUP_INTERVAL, to every
      superadmin (the offsite channel). The plaintext is removed in every case;
    * receives a backup as a document, DECRYPTS it (the current key, else the key the
      superadmin sends — that message is deleted at once), reads and checks it the same way
      the helper does (:func:`inspect`: the format, its version, every sha256, the bot's id,
      the schema), stages the plaintext where the helper takes it
      (``<HELPER_STAGING_ROOT>/restore/upload.tar.gz``, 0600) and starts the ``restore`` run;
    * after a restore that succeeded (the NEW process — the restore restarts the bot): the
      audit row, and when the backup's address is not this host's, «🌐 Смена IP» from the old
      address to the new one, started by itself (the restore's plan said so and its
      confirmation covers it), then the relays with an agent re-pointed through their agents
      (``apply`` with their own target and ports: they resolve the moved name at once instead
      of in ≤ 5 minutes). The chain lives in ``schema_meta`` (``restore_chain``) so a restart
      in between loses nothing; the drift detector keeps quiet while it is there.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import tarfile
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from aiogram.types import InlineKeyboardMarkup

from models.dto import WizardRun
from models.enums import AuditEntityType
from services.audit import AuditService
from services.errors import InvalidOperation, ServiceError
from services.notices import with_ok
from services.wizard import STATE_DIR, WizardService

logger = logging.getLogger(__name__)

# The format of scripts/wizard/vpn-bot-wizard-snapshot (tests/test_full_backup_service.py
# builds a snapshot with the helper library and reads it here). Format 2: the ONE backup — it
# also keeps (never restores) what the old offsite «system bundle» carried, and a "legacy"
# snapshot is an old offsite artifact converted for a restore (services/backup_legacy.py).
FORMAT_NAME = "vpnbot-full"
FORMAT_VERSION = 2
DB_MEMBER = "db/vpn.db"
MAX_ARCHIVE_BYTES = 14 << 20
MAX_RAW_BYTES = 96 << 20
MAX_MEMBERS = 20000
# What Telegram lets a bot download (getFile): a bigger document is refused before the download.
MAX_DOCUMENT_BYTES = 20 << 20
# The age limit of every offsite artifact (services/offsite_backup.py, BACKUP_MAX_AGE_DAYS).
MAX_AGE_DAYS = 30
MODE_BACKUP = "backup"
MODE_RESTORE = "restore"
UPLOAD_NAME = "upload.tar.gz"
RESULT_ARTIFACT = "restore-result.json"
META_LAST = "full_backup_last"
META_ATTEMPT = "full_backup_attempt"
META_CHAIN = "restore_chain"
RETRY_AFTER = timedelta(hours=1)
# A key the superadmin sent waits this long for its upload (in memory only).
HOLD_TTL = 900.0
_MEMBER_RE = re.compile(r"^(FORMAT|manifest\.json|db/vpn\.db|files/[^\x00]+)$")
_FERNET_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}=$")

# The bot's copy of THE REGISTRY (key, path, kind, restore) — tests/test_full_backup_registry.py keeps
# it equal to `vpn-bot-wizard-snapshot registry --json`. The bot never reads these paths: it
# needs them to tell what a backup restores and what it only keeps, and to place the files of
# an old offsite artifact (services/backup_legacy.py).
REGISTRY: tuple[tuple[str, str, str, str], ...] = (
    ("env", "/opt/vpn-service/.env", "file", "env"),
    ("xray_config", "/usr/local/etc/xray/config.json", "file", "replace"),
    ("hysteria", "/etc/hysteria", "dir", "replace"),
    ("danted", "/etc/danted.conf", "file", "replace"),
    ("nginx_confd", "/etc/nginx/conf.d", "dir", "replace"),
    ("site", "/var/www", "dir", "replace"),
    ("site_state", "/var/lib/vpn-bot-site", "dir", "replace"),
    ("tls", "/etc/vpn-bot/tls", "dir", "mirror"),
    ("acme", "/root/.acme.sh", "dir", "replace"),
    ("cert_state", "/var/lib/vpn-bot-cert", "dir", "replace"),
    ("totp_key", "/etc/vpn-bot/totp.key", "file", "mirror"),
    ("rescue", "/etc/vpn-bot/rescue", "dir", "mirror"),
    ("relay_ssh", "/etc/vpn-bot/relay_ssh", "dir", "mirror"),
    ("cf_token", "/etc/vpn-bot/dns_failover", "dir", "mirror"),
    ("amnezia", "/etc/amnezia", "dir", "replace"),
    ("warp_split", "/etc/vpn-bot/warp-split.list", "file", "mirror"),
    ("warp_split_off", "/etc/vpn-bot/warp-split.disabled", "file", "mirror"),
    ("uninstalled", "/etc/vpn-bot/uninstalled", "dir", "mirror"),
    ("mtproto", "/etc/mtproxy/vpn-bot", "dir", "replace"),
    ("nginx_conf", "/etc/nginx/nginx.conf", "file", "archive"),
    ("sysctl_d", "/etc/sysctl.d", "dir", "archive"),
    ("sysctl_conf", "/etc/sysctl.conf", "file", "archive"),
    ("ufw_rules", "/etc/ufw/user.rules", "file", "archive"),
    ("ufw_rules6", "/etc/ufw/user6.rules", "file", "archive"),
    ("ufw_default", "/etc/default/ufw", "file", "archive"),
    ("fail2ban", "/etc/fail2ban/jail.local", "file", "archive"),
    ("ssh", "/etc/ssh", "dir", "archive"),
    ("root_ssh_keys", "/root/.ssh/authorized_keys", "file", "archive"),
    ("systemd", "/etc/systemd", "dir", "archive"),
    ("crontabs", "/var/spool/cron/crontabs", "dir", "archive"),
    ("cron_d", "/etc/cron.d", "dir", "archive"),
    ("logrotate", "/etc/logrotate.d", "dir", "archive"),
    ("sudoers", "/etc/sudoers.d", "dir", "archive"),
    ("passwd", "/etc/passwd", "file", "archive"),
    ("group", "/etc/group", "file", "archive"),
    ("netplan", "/etc/netplan", "dir", "archive"),
    ("helpers", "/usr/local/sbin", "dir", "archive"),
    ("apt_sources", "/etc/apt/sources.list.d", "dir", "archive"),
    ("vpn_bot_etc", "/etc/vpn-bot", "dir", "archive"),
)
# The records of OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS (and configs outside the registry): kept only.
EXTRA_KEY = "extra"
ARCHIVE_KEYS = frozenset({key for key, _path, _kind, restore in REGISTRY if restore == "archive"} | {EXTRA_KEY})
# The helper's NOT_STATE: never in a snapshot (this host's own).
NOT_STATE: tuple[str, ...] = (
    "/etc/vpn-bot/claim.json", "/var/lib/vpn-bot-wizard", "/var/lib/vpn-bot-deploy", "/var/lib/vpn-bot-host-check",
    "/var/lib/vpn-bot-protocol-install", "/var/lib/vpn-bot/ssh-migration.json", "/var/lib/vpn-bot/ufw-deadman.json",
    "/var/lib/vpn-bot/warp-feeds", "/var/lib/vpn-bot-geo", "/var/lib/vpn-bot-rescue", "/etc/vpn-bot/env",
)


class FullBackupError(InvalidOperation):
    """A refused backup or restore; ``key`` is the i18n message."""


@dataclass(frozen=True, slots=True)
class SnapshotInfo:
    """What the superadmin is shown of a backup before its plan (never a value of .env)."""

    created_at: str
    hostname: str
    ipv4: str
    bot_id: int | None
    schema_version: int | None
    users: int
    keys: int
    relays: int
    protocols: tuple[str, ...]
    admin_ids: tuple[int, ...]
    claimed: tuple[int, ...]
    files: int
    size: int
    # An old offsite artifact converted for a restore: "db" | "recovery" | "system"; "" — the
    # one format. What it restores (registry keys, "db"), what it only keeps, what it drops.
    legacy: str = ""
    restores: tuple[str, ...] = ()
    kept: int = 0
    dropped: tuple[str, ...] = ()
    # The snapshot's own findings: a configuration of an installed protocol that is missing
    # (a warning), one of a protocol not installed here (skipped quietly).
    warnings: tuple[str, ...] = ()
    not_installed: tuple[str, ...] = ()

    @property
    def superadmins(self) -> frozenset[int]:
        return frozenset(self.admin_ids) | frozenset(self.claimed)

    @property
    def has_db(self) -> bool:
        return self.schema_version is not None


# --------------------------------------------------------------------------- #
# Encryption and the format
# --------------------------------------------------------------------------- #
def valid_key(key: str) -> bool:
    return bool(_FERNET_KEY_RE.match(key.strip()))


def encrypt(data: bytes, key: str) -> bytes:
    from cryptography.fernet import Fernet

    return Fernet(key.encode()).encrypt(data)


def decrypt(blob: bytes, key: str, *, max_age_days: int = MAX_AGE_DAYS, now: float | None = None) -> bytes:
    """The plaintext of an offsite artifact. Another key or a damaged file — the same error
    (Fernet authenticates the whole token: a single flipped byte fails), an old one its own."""
    from cryptography.fernet import Fernet, InvalidToken

    if not valid_key(key):
        raise FullBackupError("не ключ Fernet", key="fbk_err_key_format")
    fernet = Fernet(key.strip().encode())
    try:
        created = fernet.extract_timestamp(blob)
    except InvalidToken:
        raise FullBackupError("чужой ключ или повреждённый файл", key="fbk_err_decrypt") from None
    age = (time.time() if now is None else now) - created
    if age > max_age_days * 86400:
        raise FullBackupError("бэкап устарел", key="fbk_err_too_old",
                              params={"days": int(age // 86400), "max": max_age_days})
    try:
        return fernet.decrypt(blob)
    except InvalidToken:
        raise FullBackupError("чужой ключ или повреждённый файл", key="fbk_err_decrypt") from None


def fernet_time(blob: bytes, key: str) -> str:
    """When the token was made (UTC ISO) — the age of an old database artifact (it has no
    manifest of its own); "" when the token does not say."""
    from cryptography.fernet import Fernet

    try:
        ts = Fernet(key.strip().encode()).extract_timestamp(blob)
    except Exception:  # an InvalidToken here means the decryption above already failed
        return ""
    return datetime.fromtimestamp(ts, timezone.utc).replace(microsecond=0).isoformat()


# The variables of the old three-file offsite backup (services/offsite_backup.py, removed in
# format 2): accepted in .env, not read, one WARNING at startup (config/settings.py
# LEGACY_OFFSITE_ENV_VARS).
def warn_legacy_offsite_env(names: Iterable[str]) -> bool:
    found = sorted(set(names))
    if not found:
        return False
    logger.warning(
        "%s в .env устарели и не читаются: бэкап теперь один файл — полный снимок "
        "(OFFSITE_BACKUP_ENCRYPTION_KEY и OFFSITE_BACKUP_INTERVAL работают как прежде) — удалите их",
        ", ".join(found),
    )
    return True


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _member_of(path: str) -> str:
    return "files/" + "/".join(p for p in path.split("/") if p not in ("", ".", ".."))


def _beneath_leaf(kinds: dict[str, str]) -> bool:
    """A record beneath a symlink or a file record (a crafted snapshot: the layout would
    write through the link)."""
    for path in kinds:
        parts = path.split("/")
        if any(kinds.get("/".join(parts[:depth])) in ("symlink", "file") for depth in range(2, len(parts))):
            return True
    return False


def _count(value: object) -> int:
    """A count of the manifest as the helper wrote it (an int); anything else is 0."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def inspect(data: bytes, *, code_schema: int | None, bot_id: int | None) -> SnapshotInfo:
    """Read and check a decrypted snapshot the way the restore helper does: the format and
    its version, every member's sha256, then this bot's own refusals — another bot, a
    database newer than this code. Raises :class:`FullBackupError`."""
    if len(data) > MAX_ARCHIVE_BYTES:
        raise FullBackupError("слишком большой", key="fbk_err_too_large", params={"max": MAX_ARCHIVE_BYTES >> 20})
    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError):
        raise FullBackupError("не полный бэкап", key="fbk_err_not_full") from None
    members: dict[str, bytes] = {}
    total = 0
    with tar:
        try:
            infos = tar.getmembers()
        except (tarfile.TarError, OSError, EOFError):
            raise FullBackupError("повреждён", key="fbk_err_damaged") from None
        if len(infos) > MAX_MEMBERS:
            raise FullBackupError("повреждён", key="fbk_err_damaged")
        for info in infos:
            name = info.name
            if (not _MEMBER_RE.match(name) or ".." in name.split("/") or name in members or not info.isfile()):
                raise FullBackupError("повреждён", key="fbk_err_damaged")
            total += info.size
            if total > MAX_RAW_BYTES:
                raise FullBackupError("слишком большой", key="fbk_err_too_large", params={"max": MAX_ARCHIVE_BYTES >> 20})
            fh = tar.extractfile(info)
            if fh is None:
                raise FullBackupError("повреждён", key="fbk_err_damaged")
            try:
                members[name] = fh.read()
            except (tarfile.TarError, OSError, EOFError, ValueError):
                raise FullBackupError("повреждён", key="fbk_err_damaged") from None
    head = members.get("FORMAT", b"").decode("ascii", errors="replace").strip()
    m = re.fullmatch(rf"{FORMAT_NAME} ([0-9]{{1,4}})", head)
    if not m:
        raise FullBackupError("не полный бэкап", key="fbk_err_not_full")
    version = int(m.group(1))
    if version > FORMAT_VERSION:
        raise FullBackupError("формат новее", key="fbk_err_format_new", params={"got": version, "max": FORMAT_VERSION})
    try:
        manifest = json.loads(members.get("manifest.json", b"").decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise FullBackupError("повреждён", key="fbk_err_damaged") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT_NAME or manifest.get("version") != version:
        raise FullBackupError("повреждён", key="fbk_err_damaged")
    db = _obj(manifest.get("db"))
    image = members.get(DB_MEMBER)
    legacy = _obj(manifest.get("legacy"))
    if legacy and str(legacy.get("kind")) not in ("db", "recovery", "system"):
        raise FullBackupError("повреждён", key="fbk_err_damaged")
    if legacy and not db and image is None:
        pass  # an old recovery or system bundle: no database
    elif image is None or _sha(image) != db.get("sha256"):
        raise FullBackupError("повреждён", key="fbk_err_damaged")
    files = 0
    kinds: dict[str, str] = {}
    for rec in manifest.get("files") or []:
        if not isinstance(rec, dict) or not isinstance(rec.get("path"), str):
            raise FullBackupError("повреждён", key="fbk_err_damaged")
        kinds[rec["path"]] = str(rec.get("type"))
        if rec.get("type") == "file":
            blob = members.get(str(rec.get("member")))
            if blob is None or rec.get("member") != _member_of(rec["path"]) or _sha(blob) != rec.get("sha256"):
                raise FullBackupError("повреждён", key="fbk_err_damaged")
            files += 1
    if _beneath_leaf(kinds):
        # The helper refuses it too (vpn-bot-wizard-snapshot record_beneath_leaf).
        raise FullBackupError("повреждён", key="fbk_err_damaged")
    backup_bot = _obj(manifest.get("bot")).get("id")
    # An old artifact of the database or the system carries no bot id: the restore's plan says so.
    if bot_id is not None and backup_bot != bot_id and not (legacy and backup_bot is None):
        raise FullBackupError("другой бот", key="fbk_err_other_bot", params={"theirs": backup_bot, "ours": bot_id})
    schema = db.get("schema_version")
    if not isinstance(schema, int) and not (legacy and not db):
        raise FullBackupError("повреждён", key="fbk_err_damaged")
    if isinstance(schema, int) and code_schema is not None and schema > code_schema:
        raise FullBackupError("схема новее", key="fbk_err_schema_new", params={"got": schema, "max": code_schema})
    host = _obj(manifest.get("host"))
    protos = _obj(manifest.get("protocols"))
    sup = _obj(manifest.get("superadmins"))
    records = [rec for rec in manifest.get("files") or [] if isinstance(rec, dict)]
    restores = sorted({str(rec.get("entry")) for rec in records if rec.get("entry") not in ARCHIVE_KEYS}
                      | ({"db"} if image is not None else set()))
    kept = sum(1 for rec in records if rec.get("entry") in ARCHIVE_KEYS and rec.get("type") == "file")
    expected = [e for e in manifest.get("expected") or [] if isinstance(e, dict)]
    return SnapshotInfo(
        created_at=str(manifest.get("created_at") or ""),
        hostname=str(host.get("hostname") or ""),
        ipv4=str(host.get("expected_ipv4") or host.get("ipv4") or ""),
        bot_id=backup_bot if isinstance(backup_bot, int) else None,
        schema_version=schema if isinstance(schema, int) else None,
        users=_count(db.get("users")),
        keys=_count(db.get("keys")),
        relays=_count(db.get("relays")),
        protocols=tuple(sorted(p for p, v in protos.items() if isinstance(v, dict) and v.get("state") == "installed")),
        admin_ids=tuple(int(x) for x in sup.get("admin_ids") or [] if isinstance(x, int)),
        claimed=tuple(int(x) for x in sup.get("claimed") or [] if isinstance(x, int)),
        files=files,
        size=len(data),
        legacy=str(legacy.get("kind") or "") if legacy else "",
        restores=tuple(restores),
        kept=kept,
        dropped=tuple(str(p) for p in legacy.get("dropped") or [] if isinstance(p, str))[:200] if legacy else (),
        warnings=tuple(str(w)[:300] for w in manifest.get("warnings") or [] if isinstance(w, str))[:50],
        not_installed=tuple(str(e.get("path")) for e in expected if not e.get("present") and not e.get("installed")),
    )


async def last_backup_time(store: MetaStore) -> datetime | None:
    """When the one backup last reached a chat (the dashboard's «последний бэкап»)."""
    raw = await store.get_meta(META_LAST)
    if not raw:
        return None
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def bot_id_of(token: str) -> int | None:
    m = re.fullmatch(r"([0-9]{5,12}):[A-Za-z0-9_-]{30,}", (token or "").strip())
    return int(m.group(1)) if m else None


def code_schema_version() -> int:
    from db.database import CURRENT_SCHEMA_VERSION

    return CURRENT_SCHEMA_VERSION


def backup_filename(now: datetime) -> str:
    return f"vpnbot_full_{now.strftime('%Y%m%dT%H%M%SZ')}.tar.gz.enc"


# --------------------------------------------------------------------------- #
# The service
# --------------------------------------------------------------------------- #
class MetaStore(Protocol):
    async def get_meta(self, key: str) -> str | None: ...

    async def set_meta(self, key: str, value: str) -> None: ...


class _Users(Protocol):
    async def require_superadmin(self, user_id: int) -> object: ...


SendDocument = Callable[[int, bytes, str, str], Awaitable[bool]]


class SendMessage(Protocol):
    """A message to a chat; its id."""

    def __call__(self, chat_id: int, text: str, /, reply_markup: InlineKeyboardMarkup | None = None) -> Awaitable[int | None]: ...


@dataclass(slots=True)
class _Held:
    blob: bytes
    at: float


@dataclass(slots=True)
class RelayRepoint:
    name: str
    ok: bool
    detail: str = ""


@dataclass(slots=True)
class _Chain:
    restore: int
    old: str
    new: str
    actor: int | None
    chat: int | None
    stage: str = "ipchange"  # ipchange (to start) | waiting (its run) | done
    ipchange: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def dump(self) -> str:
        return json.dumps({"restore": self.restore, "old": self.old, "new": self.new, "actor": self.actor,
                           "chat": self.chat, "stage": self.stage, "ipchange": self.ipchange}, sort_keys=True)

    @classmethod
    def load(cls, raw: str | None) -> _Chain | None:
        if not raw:
            return None
        try:
            d = json.loads(raw)
            return cls(restore=int(d["restore"]), old=str(d["old"]), new=str(d["new"]),
                       actor=int(d["actor"]) if d.get("actor") is not None else None,
                       chat=int(d["chat"]) if d.get("chat") is not None else None,
                       stage=str(d.get("stage") or "ipchange"),
                       ipchange=int(d["ipchange"]) if d.get("ipchange") is not None else None)
        except (ValueError, KeyError, TypeError):
            return None


class FullBackupService:
    def __init__(
        self,
        *,
        wizard: WizardService | None,
        store: MetaStore,
        audit: AuditService,
        users: _Users,
        staging_root: Path,
        key: Callable[[], str],
        interval: int,
        bot_token: str,
        admins: Callable[[], Iterable[int]],
        state_dir: Path = STATE_DIR,
        relays: Any = None,
        relays_repo: Any = None,
        firewall: Any = None,
        scheduled: bool = True,
    ) -> None:
        self.wizard = wizard
        self.store = store
        self.audit = audit
        self.users = users
        self.staging_root = staging_root
        self._key = key
        self.interval = interval
        self.scheduled = scheduled
        self.bot_id = bot_id_of(bot_token)
        self.admins = admins
        self.state_dir = state_dir
        self.relays = relays
        self.relays_repo = relays_repo
        # vpn-bot-ufw-apply (services/ufw.py): the firewall follows the restored module set, as
        # after «📦 Установить» — the one owner of UFW, with its own dead-man.
        self.firewall = firewall
        # Wired by the bot layer (bot/app.py): a document / a message to a chat.
        self.send_document: SendDocument | None = None
        self.send_message: SendMessage | None = None
        self._held: dict[int, _Held] = {}
        if wizard is not None:
            wizard.register_after_success(MODE_BACKUP, self._after_backup)
            wizard.register_after_finish(MODE_BACKUP, self._discard_backup)
            wizard.register_after_success(MODE_RESTORE, self._after_restore)
            wizard.add_finish_listener(self._on_finished)
            wizard.add_tick_hook(self.tick)
            wizard.add_scheduler(self.maybe_scheduled)

    # ------------------------------------------------------------- paths
    @property
    def key(self) -> str:
        return (self._key() or "").strip()

    def backup_path(self, run_id: int) -> Path:
        return self.staging_root / "full-backup" / f"{run_id}.tar.gz"

    @property
    def upload_path(self) -> Path:
        return self.staging_root / "restore" / UPLOAD_NAME

    # ------------------------------------------------------------- backup
    async def start_backup(self, actor_user_id: int, *, chat_id: int, message_id: int) -> WizardRun:
        """«📥 Скачать полный бэкап»: a run of the read-only ``backup`` mode. SUPERADMIN; the
        TOTP is the handler's; the caller holds the wizard's ``exclusive()``."""
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        if not valid_key(self.key):
            raise FullBackupError("нет ключа", key="fbk_err_no_key")
        return await self.wizard.start(actor_user_id, MODE_BACKUP, chat_id=chat_id, message_id=message_id)

    async def last_backup(self) -> str | None:
        return await self.store.get_meta(META_LAST)

    async def schedule(self) -> tuple[int, str | None, datetime | None]:
        """(every how many hours — 0: no scheduled backup —, the last one sent, when the next is
        due) for «🗓 Расписание»; it has no hour of its own: an interval after the last one."""
        last = await self.last_backup()
        if self.interval <= 0 or not self.scheduled or not valid_key(self.key):
            return 0, last, None
        following = None
        if last:
            with contextlib.suppress(ValueError):
                at = datetime.fromisoformat(last)
                following = (at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)) + timedelta(seconds=self.interval)
        return max(1, self.interval // 3600), last, following

    def _read_plain(self, run_id: int) -> bytes:
        path = self.backup_path(run_id)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(MAX_ARCHIVE_BYTES + 1)
        if len(data) > MAX_ARCHIVE_BYTES:
            raise FullBackupError("слишком большой", key="fbk_err_too_large", params={"max": MAX_ARCHIVE_BYTES >> 20})
        return data

    def _remove_plain(self, run_id: int) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.backup_path(run_id).unlink()

    async def _after_backup(self, run: WizardRun) -> str | None:
        """The snapshot the helper left: encrypted, sent, the plaintext removed. The line
        for the report."""
        try:
            if not valid_key(self.key):
                return "❌ OFFSITE_BACKUP_ENCRYPTION_KEY: —"
            try:
                plain = await asyncio.to_thread(self._read_plain, run.id)
            except OSError as exc:
                logger.warning("full backup run %d: the snapshot is gone (%s)", run.id, exc.strerror)
                return None
            await self._log_findings(run.id, plain)
            blob = await asyncio.to_thread(encrypt, plain, self.key)
            name = backup_filename(datetime.now(timezone.utc))
            if self.send_document is None:
                return None
            if run.origin == "scheduled":
                targets = list(self.admins())
            else:
                targets = [run.chat_id] if run.chat_id is not None else []
            caption = f"{name}\nsha256 {_sha(blob)[:16]}… · {len(blob)} B"
            sent = 0
            for chat in targets:
                try:
                    if await self.send_document(chat, blob, name, caption):
                        sent += 1
                except Exception as exc:
                    logger.warning("full backup run %d: not sent to %s (%s)", run.id, chat, type(exc).__name__)
            now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            if sent:
                await self.store.set_meta(META_LAST, now)
            await self.audit.write_best_effort(
                actor_user_id=run.started_by, action="full_backup_sent", entity_type=AuditEntityType.WIZARD,
                entity_id=run.id, details={"file": name, "bytes": len(blob), "sent": sent, "targets": len(targets),
                                           "scheduled": run.origin == "scheduled"},
            )
            return f"📤 {name} ({len(blob) // 1024} KiB): {sent}/{len(targets)}"
        finally:
            await asyncio.to_thread(self._remove_plain, run.id)

    async def _log_findings(self, run_id: int, plain: bytes) -> None:
        """What the snapshot found, into bot.log: a configuration of an INSTALLED protocol that
        is missing is a warning; one of a protocol that is not installed here (removed in
        «Модули протоколов») is skipped quietly (debug)."""
        try:
            info = await asyncio.to_thread(inspect, plain, code_schema=None, bot_id=None)
        except FullBackupError as exc:
            logger.warning("full backup run %d: the snapshot does not read (%s)", run_id, exc.key)
            return
        for line in info.warnings:
            logger.warning("full backup run %d: %s", run_id, line)
        for path in info.not_installed:
            logger.debug("full backup run %d: %s skipped — its protocol is not installed here", run_id, path)

    async def _discard_backup(self, run: WizardRun) -> str | None:
        """Whatever the outcome: no plaintext stays in the RuntimeDirectory."""
        await asyncio.to_thread(self._remove_plain, run.id)
        return None

    def schedule_problem(self) -> str | None:
        """Why the scheduled backup cannot run although it is configured (the key and an
        interval are set) — logged once at startup; None when it can (or is not wanted)."""
        if self.interval <= 0 or not valid_key(self.key) or not self.scheduled:
            return None
        if self.wizard is None or not self.wizard.installed():
            return "the setup wizard's helpers are not installed (the deploy installs them)"
        return None

    async def maybe_scheduled(self) -> WizardRun | None:
        """The offsite channel's full backup, every OFFSITE_BACKUP_INTERVAL, when nothing else
        runs (the wizard's loop asks; a failed attempt waits an hour)."""
        if self.wizard is None or not self.scheduled or self.interval <= 0 or not valid_key(self.key):
            return None
        if not self.wizard.installed() or await self.wizard.active() is not None:
            return None
        now = datetime.now(timezone.utc)
        for meta, every in ((META_LAST, timedelta(seconds=self.interval)), (META_ATTEMPT, RETRY_AFTER)):
            raw = await self.store.get_meta(meta)
            if raw:
                with contextlib.suppress(ValueError):
                    last = datetime.fromisoformat(raw)
                    if last.tzinfo is None:
                        last = last.replace(tzinfo=timezone.utc)
                    if now - last < every:
                        return None
        await self.store.set_meta(META_ATTEMPT, now.replace(microsecond=0).isoformat())
        try:
            return await self.wizard.start(None, MODE_BACKUP, origin="scheduled")
        except ServiceError as exc:
            logger.warning("Scheduled full backup not started: %s", exc)
            return None

    # ------------------------------------------------------------- restore: the upload
    def hold(self, actor_user_id: int, blob: bytes) -> None:
        """An encrypted upload waiting for its key (in memory, :data:`HOLD_TTL`)."""
        self._expire()
        self._held[actor_user_id] = _Held(blob=blob, at=time.monotonic())

    def held(self, actor_user_id: int) -> bytes | None:
        self._expire()
        held = self._held.get(actor_user_id)
        return held.blob if held is not None else None

    def drop_held(self, actor_user_id: int) -> None:
        self._held.pop(actor_user_id, None)

    def _expire(self) -> None:
        now = time.monotonic()
        for user, held in list(self._held.items()):
            if now - held.at > HOLD_TTL:
                del self._held[user]

    def open_upload(self, blob: bytes, key: str | None = None) -> tuple[bytes, SnapshotInfo]:
        """Decrypt (*key*, else the configured one) and check an uploaded backup. An OLD offsite
        artifact (the database alone, the recovery bundle, the system bundle) is converted into
        a partial snapshot of the one format first (services/backup_legacy.py) — what is
        staged and restored is that snapshot."""
        from services import backup_legacy

        use = (key or self.key).strip()
        if not use:
            raise FullBackupError("нет ключа", key="fbk_err_need_key")
        plain = decrypt(blob, use)
        old = backup_legacy.read(plain)
        if old is not None:
            plain = backup_legacy.convert(old, created_at=fernet_time(blob, use))
        info = inspect(plain, code_schema=code_schema_version(), bot_id=self.bot_id)
        return plain, info

    def stage(self, plain: bytes) -> str:
        """The plaintext where the restore helper takes it (atomic, 0600, the directory 0700
        and not a symlink — tmpfs: the bot's RuntimeDirectory); its digest."""
        directory = self.upload_path.parent
        if directory.is_symlink():
            raise FullBackupError("каталог загрузки — симлинк", key="fbk_err_staging", params={"path": str(directory)})
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".upload.")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(plain)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.upload_path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        return _sha(plain)[:16]

    def discard_upload(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.upload_path.unlink()

    async def start_restore(self, actor_user_id: int, digest: str, *, chat_id: int, message_id: int | None = None,
                            info: SnapshotInfo | None = None) -> WizardRun:
        """A run of the ``restore`` mode on the staged upload: its plan first. SUPERADMIN; the
        TOTP is the handler's; the caller holds the wizard's ``exclusive()``."""
        await self.users.require_superadmin(actor_user_id)
        if self.wizard is None:
            raise ServiceError("мастер не подключён", key="wizard_unavailable")
        run = await self.wizard.start(actor_user_id, MODE_RESTORE, {"digest": digest}, chat_id=chat_id,
                                      message_id=message_id)
        await self.audit.write_best_effort(
            actor_user_id=actor_user_id, action="restore_uploaded", entity_type=AuditEntityType.WIZARD,
            entity_id=run.id,
            details={"digest": digest, **({"created_at": info.created_at, "host": info.hostname,
                                           "schema": info.schema_version} if info else {})},
        )
        return run

    # ------------------------------------------------------------- restore: after it
    def _result(self, run_id: int) -> dict[str, Any]:
        try:
            data = json.loads((self.state_dir / f"{run_id}.{RESULT_ARTIFACT}").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    async def _after_restore(self, run: WizardRun) -> str | None:
        """The restore succeeded (this is the NEW process, on the restored database): the audit
        row, and the IP change it announced, queued for the tick hook."""
        result = await asyncio.to_thread(self._result, run.id)
        await self.audit.write_best_effort(
            actor_user_id=None, action="restore_applied", entity_type=AuditEntityType.WIZARD, entity_id=run.id,
            details={"created_at": result.get("created_at"), "source_host": result.get("source_host"),
                     "restorer": run.started_by, "ip_old": result.get("ip_old"), "ip_new": result.get("ip_new")},
        )
        notes: list[str] = []
        if self.firewall is not None:
            try:
                fw = await self.firewall.apply("restoring a backup")
                notes.append(f"UFW: {fw.summary}" if fw.ok else f"the UFW rules are not applied: {fw.summary}")
            except Exception as exc:  # the report says what is left to do
                logger.warning("restore run %d: the firewall did not converge (%s: %s)", run.id, type(exc).__name__, exc)
                notes.append(f"the UFW rules are not applied: {type(exc).__name__}")
        old, new = str(result.get("ip_old") or ""), str(result.get("ip_new") or "")
        if result.get("ip_change") and old and new and old != new and not await self.store.get_meta(META_CHAIN):
            # (a restart between this hook and the report finds it queued already)
            chain = _Chain(restore=run.id, old=old, new=new, actor=run.started_by, chat=run.chat_id)
            await self.store.set_meta(META_CHAIN, chain.dump())
            notes.append(f"🌐 {old} → {new}")
        return "\n".join(notes) or None

    async def chain_pending(self) -> bool:
        """An IP change after a restore is queued or running (the drift detector keeps quiet)."""
        return bool(await self.store.get_meta(META_CHAIN))

    async def tick(self) -> bool:
        """The wizard's tick hook: once the restore's unit is gone and nothing runs, the IP
        change starts — confirmed (the restore's plan announced it, its confirmation covers
        it). True while it waits to start."""
        if self.wizard is None:
            return False
        chain = _Chain.load(await self.store.get_meta(META_CHAIN))
        if chain is None or chain.stage != "ipchange":
            return False
        if await self.wizard.active() is not None:
            return True
        if await self.wizard.unit_alive(chain.restore) is not False:
            return True
        message_id = None
        if chain.chat is not None and self.send_message is not None:
            from i18n import t

            with contextlib.suppress(Exception):
                message_id = await self.send_message(chain.chat, t("fbk_chain_ipc_starting", old=chain.old, new=chain.new))
        try:
            run = await self.wizard.start(chain.actor, "ipchange", {"old": chain.old, "new": chain.new},
                                          chat_id=chain.chat, message_id=message_id, confirmed=True)
        except ServiceError as exc:
            logger.warning("Restore: the IP change was not started (%s)", exc)
            await self.store.set_meta(META_CHAIN, "")
            if chain.chat is not None and self.send_message is not None:
                with contextlib.suppress(Exception):
                    from i18n import t

                    await self.send_message(chain.chat, t("fbk_chain_ipc_failed", old=chain.old, new=chain.new),
                                            reply_markup=with_ok())
            return False
        chain.stage, chain.ipchange = "waiting", run.id
        await self.store.set_meta(META_CHAIN, chain.dump())
        return False

    async def _on_finished(self, run: WizardRun) -> None:
        if run.mode != "ipchange":
            return
        chain = _Chain.load(await self.store.get_meta(META_CHAIN))
        if chain is None or chain.ipchange != run.id:
            return
        await self.store.set_meta(META_CHAIN, "")
        from i18n import t

        if run.state != "succeeded":
            text = t("fbk_chain_ipc_failed", old=chain.old, new=chain.new)
        else:
            results = await self.repoint_relays(chain.actor)
            lines = [t("fbk_chain_done", old=chain.old, new=chain.new)]
            if results:
                lines.append("")
                lines += [("✅" if r.ok else "❌") + f" {r.name}" + (f": {r.detail}" if r.detail else "") for r in results]
            else:
                lines.append(t("fbk_chain_no_relays"))
            text = "\n".join(lines)
        if chain.chat is not None and self.send_message is not None:
            with contextlib.suppress(Exception):
                await self.send_message(chain.chat, text, reply_markup=with_ok())

    async def repoint_relays(self, actor: int | None) -> list[RelayRepoint]:
        """Every enabled relay with an agent asked to ``apply`` its own target and ports
        again — it resolves the moved name NOW instead of on its 5-minute timer."""
        if self.relays is None or self.relays_repo is None:
            return []
        from services.relay_pairing import format_ports
        from services.relays import agent_uninstalled

        admins = sorted(self.admins())
        who = actor if actor is not None and actor in admins else (admins[0] if admins else None)
        if who is None:
            return []
        out: list[RelayRepoint] = []
        for relay in await self.relays_repo.list_all():
            agent = relay.agent
            if agent is None or not relay.enabled or agent_uninstalled(agent):
                continue
            try:
                await self.relays.change_forward(who, relay.id, target_host=agent.target_host,
                                                 tcp=format_ports(agent.tcp_ports), udp=format_ports(agent.udp_ports))
                out.append(RelayRepoint(relay.name, True, agent.target_host))
            except ServiceError as exc:
                out.append(RelayRepoint(relay.name, False, str(exc)[:120]))
        if out:
            await self.audit.write_best_effort(
                actor_user_id=who, action="restore_relays_repointed", entity_type=AuditEntityType.RELAY, entity_id=None,
                details={"relays": [{"name": r.name, "ok": r.ok} for r in out]},
            )
        return out
