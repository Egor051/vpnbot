"""The three OLD offsite artifacts, read for a restore (docs/backup-restore.md, «Old formats»).

Up to v3.5.1 the offsite loop (services/offsite_backup.py — removed) sent three files on every
OFFSITE_BACKUP_INTERVAL, each Fernet-encrypted with OFFSITE_BACKUP_ENCRYPTION_KEY:

  vpnbot_backup_<stamp>.db.enc        the database: a serialized SQLite image
  vpnbot_recovery_<stamp>.tar.gz.enc  .env + the protocols' configs: MANIFEST.json + files/<path>
  vpnbot_system_<stamp>.tar.gz.enc    the host's state: MANIFEST.json (with "summary") + files/<path>

«♻️ Восстановить из бэкапа» takes each of them ALONE. :func:`read` tells which one a decrypted
upload is (None: not an old artifact — the one format, or nothing the bot knows) and checks it
the way the old code wrote it (every member named in MANIFEST.json, every sha256);
:func:`convert` makes a PARTIAL snapshot of the one format of it (manifest "legacy"):

* each file goes to the registry entry its path is in (services/full_backup.py REGISTRY, the
  helper's own); the recovery bundle's .env — wherever OFFSITE_BACKUP_ENV_PATH had put it — is
  the registry's .env (the restore keeps this host's BOT_TOKEN and TELEGRAM_API_BASE);
* a path of an "archive" entry (SSH, systemd, UFW, the UID map …) is kept and never laid out,
  as in a new snapshot; a path that is in no entry or is this host's own (NOT_STATE: claim.json,
  the rendered env files) is dropped — the plan lists both;
* the old format knew no mode and no owner: a record is marked "keep" — the restore keeps those
  of the file it replaces, a new file is root's, 0600 (0644 under /var/www, 0755 for a script);
* nothing is removed: a mirror entry of the old artifact is laid out as "replace";
* acme.sh's --cron line in root's old crontab becomes the snapshot's acme_cron (merged, as in a
  new restore); the database brings its schema version (migrated by init_db.py), users, keys,
  relays and the claimed superadmins.

Then the restore runs on it as on any snapshot: the plan says what each part restores, the
host's own snapshot is taken first and a failure puts it back. No plaintext is written here: the
bot stages the converted snapshot exactly like a new one (FullBackupService.stage).
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sqlite3
import tarfile
from dataclasses import dataclass, field
from typing import Any

from services.full_backup import (
    DB_MEMBER,
    FORMAT_NAME,
    FORMAT_VERSION,
    MAX_ARCHIVE_BYTES,
    MAX_MEMBERS,
    MAX_RAW_BYTES,
    NOT_STATE,
    REGISTRY,
    FullBackupError,
)
from services.full_backup import _member_of as member_of
from services.full_backup import _sha as sha256

KIND_DB = "db"
KIND_RECOVERY = "recovery"
KIND_SYSTEM = "system"
ENV_PATH = next(path for key, path, _kind, _restore in REGISTRY if key == "env")
DB_PATH = "/opt/vpn-service/data/vpn.db"
_SQLITE_HEADER = b"SQLite format 3\x00"
_OLD_MEMBER_RE = re.compile(r"^(MANIFEST\.json|files/[^\x00]+)$")
_ACME_CRON_RE = re.compile(r"acme\.sh.*--cron")
_BOT_TOKEN_RE = re.compile(r"([0-9]{5,12}):[A-Za-z0-9_-]{30,}")


@dataclass(slots=True)
class OldRecord:
    path: str
    kind: str  # file | symlink
    data: bytes | None = None
    target: str | None = None


@dataclass(slots=True)
class OldArtifact:
    """One old offsite artifact, decrypted and checked."""

    kind: str
    created_at: str = ""
    records: list[OldRecord] = field(default_factory=list)
    db_image: bytes | None = None


def _damaged() -> FullBackupError:
    return FullBackupError("старый бэкап повреждён", key="fbk_err_damaged")


def read(plain: bytes) -> OldArtifact | None:
    """The old artifact *plain* is, checked; None when it is not one (the one format, or
    anything else — :func:`services.full_backup.inspect` says what)."""
    if plain[:16] == _SQLITE_HEADER:
        return OldArtifact(kind=KIND_DB, db_image=plain)
    if plain[:2] != b"\x1f\x8b":
        return None
    try:
        tar = tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError):
        return None
    members: dict[str, bytes] = {}
    total = 0
    with tar:
        try:
            infos = tar.getmembers()
        except (tarfile.TarError, OSError, EOFError):
            return None
        names = [info.name for info in infos]
        if "MANIFEST.json" not in names or "FORMAT" in names:
            return None  # not an old artifact: the one format (or something else entirely)
        if len(infos) > MAX_MEMBERS:
            raise _damaged()
        for info in infos:
            name = info.name
            if not _OLD_MEMBER_RE.match(name) or ".." in name.split("/") or name in members or not info.isfile():
                raise _damaged()
            total += info.size
            if total > MAX_RAW_BYTES:
                raise FullBackupError("слишком большой", key="fbk_err_too_large", params={"max": MAX_ARCHIVE_BYTES >> 20})
            fh = tar.extractfile(info)
            if fh is None:
                raise _damaged()
            try:
                members[name] = fh.read()
            except (tarfile.TarError, OSError, EOFError, ValueError):
                raise _damaged() from None
    try:
        manifest = json.loads(members["MANIFEST.json"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _damaged() from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise _damaged()
    kind = KIND_SYSTEM if isinstance(manifest.get("summary"), dict) else KIND_RECOVERY
    out = OldArtifact(kind=kind, created_at=str(manifest.get("created_at") or "")[:40])
    for entry in manifest["files"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"].startswith("/"):
            raise _damaged()
        if not entry.get("included"):
            continue
        path = entry["path"]
        if ".." in path.split("/") or "\x00" in path:
            raise _damaged()
        if entry.get("kind") == "symlink":
            if not isinstance(entry.get("target"), str):
                raise _damaged()
            out.records.append(OldRecord(path=path, kind="symlink", target=entry["target"]))
            continue
        blob = members.get(str(entry.get("member")))
        if blob is None or entry.get("member") != member_of(path) or sha256(blob) != entry.get("sha256"):
            raise _damaged()
        out.records.append(OldRecord(path=path, kind="file", data=blob))
    return out


def _under(path: str, base: str) -> bool:
    base = base.rstrip("/")
    return path == base or path.startswith(base + "/")


def entry_of(path: str) -> tuple[str, str] | None:
    """(key, restore) of the registry entry *path* is in — the deepest one; None when none is."""
    best: tuple[str, str, str] | None = None
    for key, base, _kind, restore in REGISTRY:
        if _under(path, base) and (best is None or len(base) > len(best[1])):
            best = (key, base, restore)
    return None if best is None else (best[0], best[2])


def _mode(path: str, data: bytes) -> int:
    if _under(path, "/var/www") or path == "/etc/hysteria/cert.pem":
        return 0o644
    return 0o755 if data.startswith(b"#!") else 0o600


# A file the old format restores where none is now is created with its service's owner
# (the old format knew no owner): hysteria-server runs as hysteria and must read its
# config, key and certificate (scripts/vpn-bot-cert: hysteria:hysteria). Everything else: root.
_SERVICE_OWNERS: tuple[tuple[str, str], ...] = (("/etc/hysteria", "hysteria"),)


def _owner(path: str) -> str:
    return next((user for prefix, user in _SERVICE_OWNERS if _under(path, prefix)), "root")


def _is_env(text: bytes) -> bool:
    """A dotenv of this bot: a ``BOT_TOKEN=`` assignment (the recovery bundle's first source
    was OFFSITE_BACKUP_ENV_PATH or the .env the bot loaded — any file name)."""
    return re.search(rb"^\s*(?:export\s+)?BOT_TOKEN\s*=", text, re.M) is not None


def _env_values(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=\s*(.*)$", line)
        if m:
            values[m.group(1)] = m.group(2).strip().strip("'\"")
    return values


def db_facts(image: bytes) -> dict[str, Any]:
    """What the plan shows of an old database (the helper's db_facts): its schema, counts,
    the claimed superadmins. FullBackupError when it is no database of this bot."""
    conn = sqlite3.connect(":memory:")
    try:
        fixed = bytearray(image)
        if len(fixed) >= 100 and (fixed[18] != 1 or fixed[19] != 1):
            fixed[18] = fixed[19] = 1  # a WAL image deserializes as a rollback-journal one
        conn.deserialize(bytes(fixed))
        row = conn.execute("PRAGMA quick_check").fetchone()
        if not row or row[0] != "ok":
            raise _damaged()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "schema_meta" not in tables or "users" not in tables:
            raise FullBackupError("не база бота", key="fbk_err_not_full")
        meta = dict(conn.execute("SELECT key, value FROM schema_meta"))
        facts: dict[str, Any] = {"schema_version": None}
        with contextlib.suppress(TypeError, ValueError):
            facts["schema_version"] = int(meta.get("schema_version"))  # type: ignore[arg-type]
        facts["users"] = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        if "vpn_keys" in tables:
            facts["keys"] = int(conn.execute("SELECT COUNT(*) FROM vpn_keys").fetchone()[0])
        if "relays" in tables:
            facts["relays"] = int(conn.execute("SELECT COUNT(*) FROM relays").fetchone()[0])
            cols = {r[1] for r in conn.execute("PRAGMA table_info(relays)")}
            if "host_key" in cols:
                facts["relays_pinned"] = int(conn.execute(
                    "SELECT COUNT(*) FROM relays WHERE host_key IS NOT NULL AND host_key != ''").fetchone()[0])
        if "claimed_superadmins" in tables:
            facts["claimed"] = sorted(int(r[0]) for r in conn.execute("SELECT telegram_user_id FROM claimed_superadmins"))
        return facts
    except sqlite3.Error:
        raise _damaged() from None
    finally:
        conn.close()


def _beneath_leaf(path: str, leaves: set[str]) -> bool:
    parts = path.split("/")
    return any("/".join(parts[:depth]) in leaves for depth in range(2, len(parts)))


def convert(old: OldArtifact, *, created_at: str = "") -> bytes:
    """The partial snapshot of the one format that restores *old* (the module's docstring)."""
    files: list[dict[str, Any]] = []
    blobs: list[tuple[str, bytes]] = []
    archived: list[str] = []
    dropped: list[str] = []
    covered: dict[str, str] = {}
    seen: set[str] = set()
    leaves: set[str] = set()
    env_text = ""
    acme_cron: list[str] = []
    env_seen = False
    for rec in sorted(old.records, key=lambda r: (r.path.count("/"), r.path)):
        path = rec.path
        if (old.kind == KIND_RECOVERY and rec.kind == "file" and not env_seen and rec.data is not None
                and (path.rsplit("/", 1)[-1] == ".env" or (entry_of(path) is None and _is_env(rec.data)))):
            path, env_seen = ENV_PATH, True
        if path == "/var/spool/cron/crontabs/root" and rec.data is not None:
            text = rec.data.decode("utf-8", errors="replace")
            acme_cron += [line for line in text.splitlines()
                          if _ACME_CRON_RE.search(line) and not line.lstrip().startswith("#")]
        where = entry_of(path)
        if where is None or any(_under(path, p) for p in NOT_STATE) or path in seen or _beneath_leaf(path, leaves):
            dropped.append(path)
            continue
        key, restore = where
        seen.add(path)
        leaves.add(path)
        covered[key] = restore
        if restore == "archive":
            archived.append(path)
        owner = _owner(path)
        record: dict[str, Any] = {"path": path, "entry": key, "owner": owner, "group": owner, "keep": True}
        if rec.kind == "symlink":
            record.update(type="symlink", target=rec.target, mode=0o777)
        else:
            assert rec.data is not None
            record.update(type="file", mode=_mode(path, rec.data), size=len(rec.data), sha256=sha256(rec.data),
                          member=member_of(path))
            blobs.append((record["member"], rec.data))
            if key == "env":
                env_text = rec.data.decode("utf-8", errors="replace")
        files.append(record)
    env = _env_values(env_text)
    token = _BOT_TOKEN_RE.fullmatch(env.get("BOT_TOKEN", "").strip())
    db: dict[str, Any] = {}
    claimed: list[int] = []
    if old.db_image is not None:
        facts = db_facts(old.db_image)
        claimed = list(facts.get("claimed") or [])
        db = {"member": DB_MEMBER, "path": DB_PATH, "size": len(old.db_image), "sha256": sha256(old.db_image),
              "schema_version": facts["schema_version"], "users": facts.get("users", 0), "keys": facts.get("keys", 0),
              "relays": facts.get("relays", 0), "relays_pinned": facts.get("relays_pinned", 0)}
        if not isinstance(db["schema_version"], int):
            raise _damaged()
    paths = {key: base for key, base, _kind, _restore in REGISTRY}
    kinds = {key: kind for key, _base, kind, _restore in REGISTRY}
    manifest: dict[str, Any] = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "created_at": old.created_at or created_at,
        "host": {"hostname": "", "ipv4": "", "expected_ipv4": ""},
        "bot": {"id": int(token.group(1)) if token else None},
        "app": {"commit": "", "code_schema_version": None},
        "db": db,
        "superadmins": {"admin_ids": sorted({int(x) for x in re.findall(r"[0-9]+", env.get("ADMIN_IDS", ""))}),
                        "claimed": claimed},
        "protocols": {},
        "acme_cron": acme_cron,
        "entries": [{"key": key, "path": paths[key], "kind": kinds[key],
                     "restore": "replace" if restore == "mirror" else restore, "present": True}
                    for key, restore in sorted(covered.items())],
        "files": files,
        "legacy": {"kind": old.kind, "covers": sorted(k for k, r in covered.items() if r != "archive")
                   + (["db"] if db else []), "archived": archived[:500], "dropped": dropped[:500]},
    }
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        _add(tar, "FORMAT", f"{FORMAT_NAME} {FORMAT_VERSION}\n".encode())
        _add(tar, "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True).encode())
        if old.db_image is not None:
            _add(tar, DB_MEMBER, old.db_image)
        for name, data in blobs:
            _add(tar, name, data)
    data = buf.getvalue()
    if len(data) > MAX_ARCHIVE_BYTES:
        raise FullBackupError("слишком большой", key="fbk_err_too_large", params={"max": MAX_ARCHIVE_BYTES >> 20})
    return data


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = 0
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(data))
