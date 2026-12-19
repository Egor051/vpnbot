"""The three OLD offsite files restore, each alone (docs/backup-restore.md, «An old file»).

Up to v3.5.1 the offsite loop sent the database, the recovery bundle and the system bundle; the
loop is gone (tests/test_backup_single_channel.py), the files a superadmin kept are not. Here
they are built exactly the way the removed code built them (services/offsite_backup.py
_snapshot_db / _build_recovery_tar / _build_system_tar, v3.5.1: MANIFEST.json + files/<path>,
the system bundle's "summary", symlinks as their target), converted by the bot
(services/backup_legacy.py) and restored by the helper on a fake fresh install
(tests/full_backup_fakes.py): each restores what it carried and nothing else, removes nothing,
and says so before the plan.

Also here: the snapshot is built from the INSTALLED protocols — the config of a removed one is
skipped silently, a missing config of an installed one is a warning (manifest, run log, bot log).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import sqlite3
import tarfile
from pathlib import Path
from typing import Any

import pytest
from full_backup_fakes import CRON, KEY, TOKEN_A, TOKEN_B, FbHost, make_source, make_target, sha, stage, take_backup

from bot.handlers import admin_backup
from services import backup_legacy
from services import full_backup as fb

pytestmark = pytest.mark.timeout(180)
RUN = 7
CREATED = "2026-12-01T03:00:00+00:00"


# --------------------------------------------------------------------------- #
# The old files, as v3.5.1 made them
# --------------------------------------------------------------------------- #
def _arcname(path: str) -> str:
    return "/".join(p for p in path.split("/") if p not in ("", ".", ".."))


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    info.mtime = 0
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(data))


def old_bundle(host: FbHost, paths: list[str], *, system: bool, links: dict[str, str] | None = None) -> bytes:
    """_build_recovery_tar (system=False) or _build_system_tar (system=True) over *host*."""
    files: list[dict[str, Any]] = []
    blobs: list[tuple[str, bytes]] = []
    for path in paths:
        entry: dict[str, Any] = {"path": path}
        if system:
            entry["kind"] = "file"
        src = host.file(path)
        if not src.is_file():
            entry.update(included=False, reason="FileNotFoundError")
            files.append(entry)
            continue
        data = src.read_bytes()
        member = "files/" + _arcname(path)
        entry.update(included=True, member=member, size=len(data), sha256=hashlib.sha256(data).hexdigest())
        files.append(entry)
        blobs.append((member, data))
    for path, target in (links or {}).items():
        files.append({"path": path, "kind": "symlink", "included": True, "target": target})
    manifest: dict[str, Any] = {"created_at": CREATED, "files": files}
    if system:
        manifest = {"created_at": CREATED, "summary": {"sources": [], "files_included": len(blobs), "files_skipped": 0,
                                                       "symlinks": len(links or {}), "skipped_by_reason": {},
                                                       "bytes_included": sum(len(b) for _, b in blobs),
                                                       "truncated": False}, "files": files}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        _add(tar, "MANIFEST.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode())
        for member, data in blobs:
            _add(tar, member, data)
    return buf.getvalue()


def old_db(host: FbHost) -> bytes:
    """_snapshot_db: the sqlite3 backup API into memory, serialized."""
    src = sqlite3.connect(host.db)
    dst = sqlite3.connect(":memory:")
    try:
        src.backup(dst)
        return dst.serialize()
    finally:
        dst.close()
        src.close()


RECOVERY_PATHS = [
    "/home/vpn/.env",  # wherever OFFSITE_BACKUP_ENV_PATH had put it: still the registry's .env
    "/usr/local/etc/xray/config.json",
    "/etc/amnezia/amneziawg/awg0.conf",  # AWG never installed: the old bundle skipped it
    "/etc/hysteria/config.yaml",
    "/etc/amnezia/out-warp.conf",
]
SYSTEM_PATHS = [
    "/root/.acme.sh/account.conf",
    "/root/.acme.sh/acme.sh",
    "/root/.acme.sh/vpn.example.net_ecc/fullchain.cer",
    "/etc/vpn-bot/tls/fullchain.pem",
    "/etc/vpn-bot/tls/privkey.pem",
    "/etc/vpn-bot/totp.key",
    "/etc/vpn-bot/dns_failover/cloudflare_token",
    "/etc/vpn-bot/claim.json",  # the old bundle carried it; a restore never writes it
    "/etc/nginx/conf.d/selfsteal.conf",
    "/var/www/selfsteal/index.html",
    "/etc/ssh/sshd_config",
    "/etc/passwd",
    "/var/spool/cron/crontabs/root",
]
SYSTEM_LINKS = {"/etc/systemd/system/multi-user.target.wants/xray.service": "/etc/systemd/system/xray.service"}


@pytest.fixture(scope="module")
def source(tmp_path_factory: pytest.TempPathFactory) -> FbHost:
    h = make_source(tmp_path_factory.mktemp("src"))
    h.write("/home/vpn/.env", h.file("/opt/vpn-service/.env").read_text(), 0o600)
    h.write("/etc/ssh/sshd_config", "Port 22\nPermitRootLogin prohibit-password\n")
    h.write("/etc/passwd", "root:x:0:0:root:/root:/bin/bash\nvpn-bot:x:998:998::/opt/vpn-service:/usr/sbin/nologin\n")
    h.write("/var/spool/cron/crontabs/root", f"# m h dom mon dow command\n{CRON}\n17 4 * * * /usr/local/sbin/other\n", 0o600)
    return h


@pytest.fixture
def target(tmp_path: Path) -> FbHost:
    return make_target(tmp_path / "b")


def _open(world_key: str, blob: bytes, tmp: Path) -> tuple[bytes, fb.SnapshotInfo]:
    svc = fb.FullBackupService(
        wizard=None, store=None, audit=None, users=None, staging_root=tmp,  # type: ignore[arg-type]
        key=lambda: world_key, interval=604800, bot_token=TOKEN_B, admins=lambda: [], state_dir=tmp,
    )
    return svc.open_upload(blob)


def _restore(target: FbHost, plain: bytes) -> str:
    digest = stage(target, plain)
    plan = target.wizard("vpn-bot-wizard-restore", "plan", RUN, f"digest={digest}")
    assert plan.returncode == 0, plan.stdout + plan.stderr
    text = str([e for e in target.events(RUN) if e["event"] == "plan"][-1]["text"])
    assert "BLOCKING" not in text, text
    for step in ("apply", "verify"):
        result = target.wizard("vpn-bot-wizard-restore", step, RUN, f"digest={digest}")
        assert result.returncode == 0, target.file(f"/var/log/vpn-bot-wizard/{RUN}.log").read_text()
    return text


# --------------------------------------------------------------------------- #
# Reading and converting (the bot)
# --------------------------------------------------------------------------- #
def test_each_old_file_is_told_apart_and_the_one_format_is_not_old(source: FbHost) -> None:
    assert backup_legacy.read(old_db(source)).kind == "db"  # type: ignore[union-attr]
    assert backup_legacy.read(old_bundle(source, RECOVERY_PATHS, system=False)).kind == "recovery"  # type: ignore[union-attr]
    assert backup_legacy.read(old_bundle(source, SYSTEM_PATHS, system=True)).kind == "system"  # type: ignore[union-attr]
    assert backup_legacy.read(take_backup(source, run_id=31)) is None
    assert backup_legacy.read(b"not a backup at all") is None


@pytest.mark.parametrize("case", ["sha", "member", "escape"])
def test_a_tampered_old_bundle_is_refused(source: FbHost, case: str) -> None:
    data = old_bundle(source, ["/etc/vpn-bot/totp.key"], system=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        manifest = json.loads(tar.extractfile("MANIFEST.json").read())  # type: ignore[union-attr]
        blob = tar.extractfile("files/etc/vpn-bot/totp.key").read()  # type: ignore[union-attr]
    entry = manifest["files"][0]
    member = "files/etc/vpn-bot/totp.key"
    if case == "sha":
        blob = b"changed\n"
    elif case == "member":
        entry["member"] = "files/etc/vpn-bot/other"
    else:
        entry["path"] = "/etc/vpn-bot/../../root/.ssh/authorized_keys"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        _add(tar, "MANIFEST.json", json.dumps(manifest).encode())
        _add(tar, member, blob)
    with pytest.raises(fb.FullBackupError) as err:
        backup_legacy.read(buf.getvalue())
    assert err.value.key == "fbk_err_damaged"


def test_the_bot_says_what_each_old_file_restores(source: FbHost, tmp_path: Path) -> None:
    db_plain, db_info = _open(KEY, fb.encrypt(old_db(source), KEY), tmp_path)
    assert db_info.legacy == "db" and db_info.has_db and db_info.restores == ("db",)
    assert db_info.bot_id is None and db_info.users == 3 and db_info.claimed == (222,)
    assert fb.inspect(db_plain, code_schema=None, bot_id=None).legacy == "db"

    _, rec = _open(KEY, fb.encrypt(old_bundle(source, RECOVERY_PATHS, system=False), KEY), tmp_path)
    assert rec.legacy == "recovery" and not rec.has_db
    assert set(rec.restores) == {"env", "xray_config", "hysteria", "amnezia"}
    assert rec.bot_id is not None and rec.kept == 0

    _, sys_info = _open(KEY, fb.encrypt(old_bundle(source, SYSTEM_PATHS, system=True, links=SYSTEM_LINKS), KEY), tmp_path)
    assert sys_info.legacy == "system" and not sys_info.has_db
    assert {"acme", "tls", "totp_key", "cf_token", "nginx_confd", "site"} <= set(sys_info.restores)
    assert not {"ssh", "passwd", "crontabs", "systemd"} & set(sys_info.restores)
    assert sys_info.kept >= 3  # sshd_config, /etc/passwd, the crontab, the unit link
    assert "/etc/vpn-bot/claim.json" in sys_info.dropped

    texts = {
        "db": "\n".join(admin_backup.legacy_text(db_info)),
        "recovery": "\n".join(admin_backup.legacy_text(rec)),
        "system": "\n".join(admin_backup.legacy_text(sys_info)),
    }
    assert "xray_config" in texts["recovery"] and "/usr/local/etc/xray/config.json" in texts["recovery"]
    assert "totp_key" in texts["system"] and "claim.json" in texts["system"]
    assert "db" not in admin_backup._restored_parts(rec)
    for text in texts.values():
        for secret in ("TOTPKEY-A", "CFTOKEN-A", "PRIVATE-A", TOKEN_A.split(":")[1]):
            assert secret not in text
    accepted = admin_backup.accepted_text(db_info, 222)
    assert "222" in accepted


def test_an_old_file_of_another_bot_is_refused(source: FbHost, tmp_path: Path) -> None:
    bundle = old_bundle(source, RECOVERY_PATHS, system=False)
    svc_key = KEY
    other = fb.FullBackupService(
        wizard=None, store=None, audit=None, users=None, staging_root=tmp_path,  # type: ignore[arg-type]
        key=lambda: svc_key, interval=604800, bot_token="987654321:" + "C" * 35, admins=lambda: [],
        state_dir=tmp_path,
    )
    with pytest.raises(fb.FullBackupError) as err:
        other.open_upload(fb.encrypt(bundle, KEY))
    assert err.value.key == "fbk_err_other_bot"


# --------------------------------------------------------------------------- #
# Restoring (the helper, on a fresh install)
# --------------------------------------------------------------------------- #
def test_the_old_database_restores_the_database_alone(source: FbHost, target: FbHost) -> None:
    before = target.tree()
    env_before = target.file("/opt/vpn-service/.env").read_text()
    plain = backup_legacy.convert(backup_legacy.read(old_db(source)), created_at=CREATED)  # type: ignore[arg-type]
    text = _restore(target, plain)
    assert "the database alone" in text and "It restores only: db" in text
    assert ".env: not in this backup" in text
    assert "WARNING: an old-format backup carries no bot id" in text
    assert {r[0] for r in target.sql("SELECT telegram_user_id FROM users")} == {111, 222, 500}
    assert target.sql("SELECT telegram_user_id FROM claimed_superadmins") == [(222,)]
    assert target.file("/opt/vpn-service/.env").read_text() == env_before
    assert not target.file("/etc/vpn-bot/claim.json").exists()  # the database's superadmins: claim closed
    after = target.tree()
    assert {k: v for k, v in after.items() if k != "etc/vpn-bot/claim.json"} == \
        {k: v for k, v in before.items() if k != "etc/vpn-bot/claim.json"}


def test_the_old_recovery_bundle_restores_env_and_configs_not_the_database(source: FbHost, target: FbHost) -> None:
    users_before = target.sql("SELECT telegram_user_id FROM users")
    plain = backup_legacy.convert(backup_legacy.read(old_bundle(source, RECOVERY_PATHS, system=False)))  # type: ignore[arg-type]
    text = _restore(target, plain)
    assert "the recovery bundle" in text and "Database: not in this backup" in text
    assert target.sql("SELECT telegram_user_id FROM users") == users_before
    assert target.file("/etc/vpn-bot/claim.json").exists()  # no database: this host's claim stays
    for rel in ("/usr/local/etc/xray/config.json", "/etc/hysteria/config.yaml", "/etc/amnezia/out-warp.conf"):
        assert sha(target.file(rel)) == sha(source.file(rel)), rel
        assert target.file(rel).stat().st_mode & 0o777 == 0o600, rel  # new here: root's, 0600
    env = target.file("/opt/vpn-service/.env").read_text()
    assert f"BOT_TOKEN={TOKEN_B}" in env and "XRAY_PUBLIC_HOST=vpn.example.net" in env
    assert "TELEGRAM_API_BASE=http://127.0.0.1:8081" in env
    assert not target.file("/home/vpn/.env").exists()  # laid out as THE .env, nowhere else
    # Nothing removed: what the old bundle did not carry stays.
    for kept in ("/etc/vpn-bot/tls/stale.pem", "/etc/vpn-bot/uninstalled/xray", "/etc/vpn-bot/totp.key"):
        assert target.file(kept).exists(), kept


def test_the_old_system_bundle_restores_the_hosts_state_and_keeps_the_rest(source: FbHost, target: FbHost) -> None:
    target.write("/etc/vpn-bot/tls/privkey.pem", "OLD KEY\n", 0o640)
    target.write("/etc/ssh/sshd_config", "Port 2222\n")
    passwd_before = target.file("/etc/passwd").read_bytes() if target.file("/etc/passwd").exists() else None
    plain = backup_legacy.convert(backup_legacy.read(  # type: ignore[arg-type]
        old_bundle(source, SYSTEM_PATHS, system=True, links=SYSTEM_LINKS)))
    text = _restore(target, plain)
    assert "the system bundle" in text and "Kept in the backup, NOT restored" in text
    log = target.file(f"/var/log/vpn-bot-wizard/{RUN}.log").read_text()
    for secret in ("TOTPKEY-A", "CFTOKEN-A", "SAVED_CF_Token=x", "KEY\n"):
        assert secret not in text and secret not in log, secret
    assert "/etc/vpn-bot/claim.json" in text  # listed as not restored
    for rel in ("/root/.acme.sh/account.conf", "/etc/vpn-bot/totp.key", "/etc/vpn-bot/dns_failover/cloudflare_token",
                "/etc/vpn-bot/tls/fullchain.pem", "/etc/nginx/conf.d/selfsteal.conf", "/var/www/selfsteal/index.html"):
        assert sha(target.file(rel)) == sha(source.file(rel)), rel
    # A file this host had keeps its mode (the old bundle recorded none); a script stays executable.
    assert target.file("/etc/vpn-bot/tls/privkey.pem").stat().st_mode & 0o777 == 0o640
    assert target.file("/root/.acme.sh/acme.sh").stat().st_mode & 0o777 == 0o755
    assert target.file("/var/www/selfsteal/index.html").stat().st_mode & 0o777 == 0o644
    # Kept, never laid out: sshd, the UID map, the unit link; the claim is this host's own.
    assert target.file("/etc/ssh/sshd_config").read_text() == "Port 2222\n"
    assert (target.file("/etc/passwd").read_bytes() if target.file("/etc/passwd").exists() else None) == passwd_before
    assert not target.file("/etc/systemd/system/multi-user.target.wants/xray.service").is_symlink()
    assert target.file("/etc/vpn-bot/claim.json").read_text() == '{"sha256": "pending"}\n'
    # acme.sh's cron line merged — never the rest of the old crontab.
    crontab = (target.bin.parent / "crontab").read_text()
    assert CRON in crontab and "/usr/local/sbin/other" not in crontab
    # Nothing removed (tls is a mirror entry in a full snapshot).
    assert target.file("/etc/vpn-bot/tls/stale.pem").exists()
    assert target.file("/etc/vpn-bot/uninstalled/xray").exists()


@pytest.mark.parametrize("own_db_path", [False, True], ids=["host_has_no_db_path", "host_sets_db_path"])
def test_a_renamed_env_restores_as_the_env_and_never_moves_the_database(
    source: FbHost, target: FbHost, own_db_path: bool,
) -> None:
    """The recovery bundle's first source was OFFSITE_BACKUP_ENV_PATH — any file name. Its
    DB_PATH names the OLD host's database: a restore without a database keeps this host's."""
    custom = "/opt/config/production.env"
    source.write(custom, source.file("/opt/vpn-service/.env").read_text() + "DB_PATH=/srv/old-host/vpn.db\n", 0o600)
    try:
        bundle = old_bundle(source, [custom, *RECOVERY_PATHS[1:]], system=False)
    finally:
        source.file(custom).unlink()
    if own_db_path:
        env = target.file("/opt/vpn-service/.env")
        env.write_text(env.read_text() + "DB_PATH=/opt/vpn-service/data/vpn.db\n")
    plain = backup_legacy.convert(backup_legacy.read(bundle))  # type: ignore[arg-type]
    assert [r["path"] for r in _manifest(plain)["files"] if r["entry"] == "env"] == ["/opt/vpn-service/.env"]
    text = _restore(target, plain)
    assert "BOT_TOKEN, TELEGRAM_API_BASE, DB_PATH stay this host's" in text
    changed = next(line for line in text.splitlines() if line.startswith(".env:")).split(";")[0]
    assert "XRAY_PUBLIC_HOST" in changed and "DB_PATH" not in changed
    env_text = target.file("/opt/vpn-service/.env").read_text()
    assert "XRAY_PUBLIC_HOST=vpn.example.net" in env_text and f"BOT_TOKEN={TOKEN_B}" in env_text
    assert "/srv/old-host" not in env_text
    assert ("DB_PATH=/opt/vpn-service/data/vpn.db" in env_text) is own_db_path
    assert not target.file(custom).exists()


# The snapshot helper, in its own process under the fake root (lib reads the seam at import).
_DRIVER = r'''
import importlib.machinery, importlib.util, json, os, sys
from pathlib import Path

loader = importlib.machinery.SourceFileLoader("snapshot_under_test", sys.argv[1])
spec = importlib.util.spec_from_loader(loader.name, loader)
mod = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = mod
loader.exec_module(mod)
if sys.argv[2] == "raw":
    mod.MAX_RAW_BYTES = int(sys.argv[3])
    built = mod.build()
    snap = mod.read(built.data)  # the reader takes what the writer made
    print(json.dumps({"files": [r["path"] for r in snap.file_records()], "skipped": built.manifest["skipped"],
                      "warnings": built.manifest["warnings"]}))
else:  # owners: as root (the seam off), host paths still under the fake root, nothing changed
    root = os.environ["VPN_BOT_WIZARD_ROOT"].rstrip("/")
    snap = mod.read_file(Path(sys.argv[3]))
    as_root = set(sys.argv[4:])
    calls = []
    mod.lib.SELFTEST = False
    mod.lib.host_path = lambda p: Path(root + str(p))
    mod.os.geteuid = lambda: 0
    mod.owner_uid = lambda host: 0 if str(host)[len(root):] in as_root else 998
    mod.resolve_owner = lambda user, group: (999, 999) if user == "hysteria" else (0, 0)
    mod.os.chown = lambda host, uid, gid, follow_symlinks=True: calls.append([str(host)[len(root):], uid])
    still = mod.fix_owners(snap, [str(r["path"]) for r in snap.restorable_records()])
    print(json.dumps({"chown": calls, "still": still}))
'''


def _drive(host: FbHost, *args: str) -> dict[str, Any]:
    from test_wizard_helpers import WIZ

    result = host.run_py(["-c", _DRIVER, str(WIZ / "vpn-bot-wizard-snapshot"), *args])
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def test_an_old_hysteria_config_gets_its_services_owner(source: FbHost, tmp_path: Path) -> None:
    """hysteria-server runs as hysteria: a config the old format brings where none was is
    created root's (the user may not exist yet) and handed over once it does — never a file
    this host already had (it keeps its owner)."""
    plain = backup_legacy.convert(backup_legacy.read(old_bundle(source, RECOVERY_PATHS, system=False)))  # type: ignore[arg-type]
    owners = {r["path"]: (r["owner"], r["group"]) for r in _manifest(plain)["files"]}
    assert owners["/etc/hysteria/config.yaml"] == ("hysteria", "hysteria")
    assert owners["/usr/local/etc/xray/config.json"] == ("root", "root")
    assert owners["/opt/vpn-service/.env"] == ("root", "root")
    snap = tmp_path / "plain.tar.gz"
    snap.write_bytes(plain)
    created = _drive(source, "owners", str(snap), "/etc/hysteria/config.yaml", "/usr/local/etc/xray/config.json")
    assert created == {"chown": [["/etc/hysteria/config.yaml", 999]], "still": []}
    had = _drive(source, "owners", str(snap))  # every file owned by its service already
    assert had == {"chown": [], "still": []}


def test_the_archive_part_is_left_out_before_the_reader_would_refuse_the_backup(source: FbHost) -> None:
    """read() refuses a snapshot whose members expand past MAX_RAW_BYTES; the archive part
    (≤ 16 MiB, budgeted apart from the restorable state) went past it unnoticed."""
    sysctl = "/etc/sysctl.conf"  # an archive entry
    source.write(sysctl, b"#" * (600 << 10))
    try:
        roomy = _drive(source, "raw", str(96 << 20))
        tight = _drive(source, "raw", str(3 << 19))  # 1.5 MiB: the restorable state fits, not with 600 KiB more
    finally:
        source.file(sysctl).unlink()
    assert sysctl in roomy["files"] and not roomy["warnings"]
    assert sysctl not in tight["files"]
    assert {"path": sysctl, "entry": "sysctl_conf", "reason": "snapshot_size_limit", "size": 600 << 10} in tight["skipped"]
    assert any("before compression" in w for w in tight["warnings"])
    assert "/opt/vpn-service/.env" in tight["files"]


# --------------------------------------------------------------------------- #
# Which protocols the snapshot covers
# --------------------------------------------------------------------------- #
def _manifest(data: bytes) -> dict[str, Any]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        return json.loads(tar.extractfile("manifest.json").read())  # type: ignore[no-any-return,union-attr]


def test_a_removed_protocols_config_is_skipped_without_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    host = make_source(tmp_path / "s")
    host.file("/etc/mtproxy/vpn-bot/mtproxy.env").unlink()  # MTProto removed: no probe finds it
    host.file("/etc/hysteria/config.yaml").unlink()  # Hysteria2 never installed here
    data = take_backup(host, run_id=41)
    manifest = _manifest(data)
    assert manifest["warnings"] == []
    log = host.file("/var/log/vpn-bot-wizard/41.log").read_text()
    assert "WARNING" not in log and "debug:" in log
    info = fb.inspect(data, code_schema=None, bot_id=None)
    assert info.warnings == () and "/etc/hysteria/config.yaml" in info.not_installed
    with caplog.at_level(logging.DEBUG, logger=fb.logger.name):
        import asyncio

        svc = fb.FullBackupService(
            wizard=None, store=None, audit=None, users=None, staging_root=tmp_path,  # type: ignore[arg-type]
            key=lambda: KEY, interval=0, bot_token=TOKEN_A, admins=lambda: [], state_dir=tmp_path,
        )
        asyncio.run(svc._log_findings(41, data))
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("not installed" in r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG)


def test_a_missing_config_of_an_installed_protocol_is_a_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    host = make_source(tmp_path / "s")
    host.file("/usr/local/etc/xray/config.json").unlink()  # xray IS installed (make_source)
    data = take_backup(host, run_id=42)
    manifest = _manifest(data)
    assert any("/usr/local/etc/xray/config.json" in w for w in manifest["warnings"])
    assert "WARNING" in host.file("/var/log/vpn-bot-wizard/42.log").read_text()
    svc = fb.FullBackupService(
        wizard=None, store=None, audit=None, users=None, staging_root=tmp_path,  # type: ignore[arg-type]
        key=lambda: KEY, interval=0, bot_token=TOKEN_A, admins=lambda: [], state_dir=tmp_path,
    )
    import asyncio

    with caplog.at_level(logging.WARNING, logger=fb.logger.name):
        asyncio.run(svc._log_findings(42, data))
    assert any("/usr/local/etc/xray/config.json" in r.getMessage() for r in caplog.records)


def test_the_deprecated_variables_log_one_warning_and_change_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=fb.logger.name):
        assert fb.warn_legacy_offsite_env([]) is False
        assert fb.warn_legacy_offsite_env(["OFFSITE_BACKUP_INCLUDE_SYSTEM", "OFFSITE_BACKUP_INCLUDE_CONFIGS"]) is True
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and "OFFSITE_BACKUP_INCLUDE_CONFIGS, OFFSITE_BACKUP_INCLUDE_SYSTEM" in lines[0]


@pytest.mark.parametrize("value", ["true", "garbage", "/not/an/abs,,path*", ""])
def test_the_deprecated_variables_never_stop_the_bot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str) -> None:
    """Old .env files keep them: accepted whatever they hold, listed for the one warning."""
    from config.settings import LEGACY_OFFSITE_ENV_VARS, load_settings

    monkeypatch.setenv("BOT_TOKEN", "token")
    monkeypatch.setenv("ADMIN_IDS", "1")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "vpn.db"))
    monkeypatch.setenv("OFFSITE_BACKUP_INTERVAL", "3600")
    for name in LEGACY_OFFSITE_ENV_VARS:
        monkeypatch.setenv(name, value)
    settings = load_settings()
    assert settings.legacy_offsite_env_vars == LEGACY_OFFSITE_ENV_VARS
    assert settings.offsite_backup_interval == 3600
