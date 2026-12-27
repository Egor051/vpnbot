"""THE REGISTRY of the full snapshot (scripts/wizard/vpn-bot-wizard-snapshot, docs/backup-restore.md).

A snapshot that quietly misses one piece of state is a restore that quietly breaks one thing.
These tests fail when:

* a piece the move needs (the database, .env, the protocols' configs, nginx and the site, the
  certificate and the ACME account, the TOTP key, the relays' SSH key, the Cloudflare token,
  WARP, the markers, the protocol list) has no registry entry;
* the code names a state path under /etc/vpn-bot or /var/lib/vpn-bot* — or a default path of
  a protocol's configuration in config/settings.py — that is neither in the registry nor
  deliberately left out (NOT_STATE, with its reason);
* the bot's reader (services/full_backup.py) and the helpers disagree on the format, or the
  restore creates a service account differently from vpn-bot-protocol-install;
* a path one of the three OLD offsite artifacts carried (the database, the recovery bundle, the
  system bundle — v3.5.1) is not in the one backup that replaced them.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import services.full_backup as fb

ROOT = Path(__file__).resolve().parents[1]
WIZ = ROOT / "scripts" / "wizard"
SNAPSHOT = WIZ / "vpn-bot-wizard-snapshot"
RESTORE = WIZ / "vpn-bot-wizard-restore"
BACKUP = WIZ / "vpn-bot-wizard-backup"
INSTALLER = ROOT / "scripts" / "vpn-bot-protocol-install"

# What the move needs (the task's list), by registry key — or a special piece (no path of its own).
REQUIRED = {
    "db": "the database (a consistent snapshot, not the file and its WAL)",
    "env": ".env",
    "xray_config": "xray config",
    "hysteria": "hy2 config",
    "danted": "SOCKS5 config",
    "nginx_confd": "nginx",
    "site": "the decoy site",
    "tls": "the certificate",
    "acme": "the certificates and the ACME account",
    "cert_state": "vpn-bot-cert's adopted domain",
    "acme_cron": "acme.sh renews",
    "totp_key": "totp.key",
    "rescue": "the rescue bot: its token, whom it answers, their TOTP secrets",
    "relay_ssh": "the relays' management SSH key (pinned host keys: relays.host_key, in db)",
    "cf_token": "the Cloudflare token",
    "amnezia": "the WARP account and config",
    "warp_split": "WARP split list",
    "warp_split_off": "the warp-split.disabled marker",
    "uninstalled": "the uninstalled markers",
    "mtproto": "MTProxy's managed env",
    "protocols": "the installed protocols and their versions",
}


@pytest.fixture(scope="module")
def registry() -> dict[str, object]:
    out = subprocess.run([sys.executable, "-I", str(SNAPSHOT), "registry", "--json"], capture_output=True, text=True,
                         timeout=30, check=True)
    data = json.loads(out.stdout)
    assert isinstance(data, dict)
    return data


def _entries(registry: dict[str, object]) -> list[dict[str, str]]:
    entries = registry["entries"]
    assert isinstance(entries, list)
    return entries


def _covered(path: str, registry: dict[str, object]) -> bool:
    for entry in _entries(registry):
        base = entry["path"].rstrip("/")
        if path == base or path.startswith(base + "/"):
            return True
    not_state = registry["not_state"]
    assert isinstance(not_state, dict)
    return any(path == p or path.startswith(p.rstrip("/") + "/") for p in not_state)


def test_registry_names_every_piece_the_move_needs(registry: dict[str, object]) -> None:
    keys = {e["key"] for e in _entries(registry)} | set(registry["special"])  # type: ignore[arg-type]
    missing = {k: why for k, why in REQUIRED.items() if k not in keys}
    assert missing == {}


def test_every_entry_has_a_restore_policy_and_a_reason(registry: dict[str, object]) -> None:
    for e in _entries(registry):
        assert e["restore"] in ("replace", "mirror", "env", "archive"), e
        assert e["kind"] in ("file", "dir"), e
        assert e["path"].startswith("/") and e["what"], e
    not_state = registry["not_state"]
    assert isinstance(not_state, dict) and all(isinstance(v, str) and v for v in not_state.values())
    assert "/etc/vpn-bot/claim.json" in not_state
    assert registry["host_local_env"] == ["BOT_TOKEN", "TELEGRAM_API_BASE"]


def _code_files() -> list[Path]:
    out: list[Path] = []
    for top in ("scripts", "deploy", "services", "config", "bot", "warp", "adapters", "hy2_auth", "subscription_server"):
        for path in (ROOT / top).rglob("*"):
            if path.is_file() and path.suffix not in (".md", ".pyc") and "__pycache__" not in path.parts:
                out.append(path)
    return out


_ETC = re.compile(r"/etc/vpn-bot/[A-Za-z0-9_.-]+")
_VAR = re.compile(r"/var/lib/vpn-bot[A-Za-z0-9_-]*(?:/[A-Za-z0-9_.-]+)?")


def test_every_state_path_the_code_names_is_in_the_registry_or_left_out_on_purpose(registry: dict[str, object]) -> None:
    unknown: dict[str, str] = {}
    for path in _code_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for m in [*_ETC.finditer(text), *_VAR.finditer(text)]:
            found = m.group(0).rstrip(".")
            # The bot user's home (BOT_HOME) is only a parent: what lives in it is listed one by one.
            if found in ("/var/lib/vpn-bot", "/etc/vpn-bot"):
                continue
            if not _covered(found, registry):
                unknown.setdefault(found, str(path.relative_to(ROOT)))
    assert unknown == {}, "state paths neither in the snapshot's REGISTRY nor in NOT_STATE: " + json.dumps(unknown, indent=1)


@pytest.mark.parametrize("name", ["XRAY_CONFIG_PATH", "HYSTERIA2_CONFIG_PATH", "AWG_CONFIG_PATH", "WARP_CONFIG_PATH"])
def test_the_protocols_default_config_paths_are_in_the_registry(registry: dict[str, object], name: str) -> None:
    """The default of every protocol's configuration (load_settings) is in a registry entry."""
    text = (ROOT / "config" / "settings.py").read_text(encoding="utf-8")
    m = re.search(rf'_optional\("{name}", "(/[^"]+)"\)', text)
    assert m, f"no default for {name} in config/settings.py"
    assert _covered(m.group(1), registry), f"{name} = {m.group(1)} is not in the snapshot's registry"


def test_mtproxys_managed_env_is_in_the_registry(registry: dict[str, object]) -> None:
    from config.settings import Settings

    default = Settings.__dataclass_fields__["mtproto_managed_env_path"].default
    assert isinstance(default, Path) and _covered(str(default), registry)


def test_the_bots_reader_speaks_the_helpers_format() -> None:
    text = SNAPSHOT.read_text(encoding="utf-8")

    def const(name: str) -> str:
        m = re.search(rf"^{name} = (.+?)(?:\s+#.*)?$", text, re.MULTILINE)
        assert m, name
        return m.group(1).strip()

    assert const("FORMAT_NAME") == repr(fb.FORMAT_NAME).replace("'", '"')
    assert int(const("FORMAT_VERSION")) == fb.FORMAT_VERSION
    assert const("DB_MEMBER") == f'"{fb.DB_MEMBER}"'
    assert eval(const("MAX_ARCHIVE_BYTES")) == fb.MAX_ARCHIVE_BYTES  # noqa: S307 — "14 << 20", a literal of the helper
    assert eval(const("MAX_RAW_BYTES")) == fb.MAX_RAW_BYTES  # noqa: S307
    assert int(const("MAX_MEMBERS")) == fb.MAX_MEMBERS
    # The encrypted snapshot still fits what Telegram lets a bot download (Fernet: base64 of the
    # tar.gz + 57 bytes).
    assert (fb.MAX_ARCHIVE_BYTES + 16) * 4 // 3 + 100 < fb.MAX_DOCUMENT_BYTES


def test_the_helpers_and_the_bot_agree_on_the_staging_paths() -> None:
    backup = BACKUP.read_text(encoding="utf-8")
    restore = RESTORE.read_text(encoding="utf-8")
    assert 'BOT_RUNTIME = "/run/vpn-bot"' in backup and 'OUT_DIR = f"{BOT_RUNTIME}/full-backup"' in backup
    assert 'UPLOAD_DIR = "/run/vpn-bot/restore"' in restore
    svc = fb.FullBackupService.__new__(fb.FullBackupService)
    svc.staging_root = Path("/run/vpn-bot")
    assert str(svc.backup_path(5)) == "/run/vpn-bot/full-backup/5.tar.gz"
    assert str(svc.upload_path) == f"/run/vpn-bot/restore/{fb.UPLOAD_NAME}"
    assert f'UPLOAD_FILE = f"{{UPLOAD_DIR}}/{fb.UPLOAD_NAME}"' in restore
    assert f'RESULT_ARTIFACT = "{fb.RESULT_ARTIFACT}"' in restore


def test_the_restore_creates_service_accounts_like_the_installer() -> None:
    installer = INSTALLER.read_text(encoding="utf-8")
    restore = RESTORE.read_text(encoding="utf-8")
    for name in ("HY2_UID", "BOT_HOME", "NOLOGIN", "BOT_USER", "HY2_USER"):
        theirs = re.search(rf"^{name} = (.+)$", installer, re.MULTILINE)
        ours = re.search(rf"^{name} = (.+)$", restore, re.MULTILINE)
        assert theirs and ours, name
        assert ours.group(1).split("#")[0].strip() == theirs.group(1).split("#")[0].strip(), name
    # The same useradd arguments as the installer's `users` step.
    assert '"useradd", "--system", "--user-group", "--no-create-home", "--home-dir", "/nonexistent"' in installer
    assert '"useradd", "--system", "--user-group", "--no-create-home", "--home-dir", "/nonexistent"' in restore
    assert '"useradd", "--system", "--gid", BOT_USER, "--home-dir", BOT_HOME, "--no-create-home"' in installer
    assert '"useradd", "--system", "--gid", BOT_USER, "--home-dir", BOT_HOME, "--no-create-home"' in restore


def test_the_helpers_are_registered_for_deploy_and_install() -> None:
    deploy = (ROOT / "scripts" / "deploy.sh").read_text(encoding="utf-8")
    install = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    for name in ("vpn-bot-wizard-snapshot", "vpn-bot-wizard-backup", "vpn-bot-wizard-restore"):
        assert f'"scripts/wizard/{name}|/usr/local/sbin/{name}|required"' in deploy, name
        assert f"  scripts/wizard/{name}\n" in install, name


# --------------------------------------------------------------------------- #
# The three old offsite artifacts (v3.5.1, services/offsite_backup.py — removed) and the
# one backup that replaced them. Their sets, as config/settings.py and bot/app.py built them:
# --------------------------------------------------------------------------- #
OLD_RECOVERY_BUNDLE = (  # .env + the protocols' configs (their defaults)
    "/opt/vpn-service/.env",
    "/usr/local/etc/xray/config.json",
    "/etc/amnezia/amneziawg/awg0.conf",
    "/etc/mtproxy/vpn-bot/managed-secrets.json",
    "/etc/mtproxy/vpn-bot/mtproxy.env",
    "/etc/amnezia/out-warp.conf",
    "/etc/hysteria/config.yaml",
)
OLD_SYSTEM_BUNDLE = (  # DEFAULT_OFFSITE_SYSTEM_PATHS
    "/root/.acme.sh", "/etc/vpn-bot", "/etc/hysteria", "/etc/nginx/conf.d", "/etc/nginx/nginx.conf",
    "/etc/danted.conf", "/etc/sysctl.d", "/etc/sysctl.conf", "/etc/ufw/user.rules", "/etc/ufw/user6.rules",
    "/etc/default/ufw", "/etc/fail2ban/jail.local", "/etc/ssh", "/root/.ssh/authorized_keys", "/etc/systemd",
    "/var/spool/cron/crontabs", "/etc/cron.d", "/etc/logrotate.d", "/etc/sudoers.d", "/etc/passwd", "/etc/group",
    "/etc/netplan", "/etc/amnezia", "/usr/local/sbin", "/etc/apt/sources.list.d", "/var/www",
)


def _entry_covering(path: str, registry: dict[str, object]) -> dict[str, str] | None:
    best = None
    for entry in _entries(registry):
        base = entry["path"].rstrip("/")
        if (path == base or path.startswith(base + "/")) and (best is None or len(base) > len(best["path"])):
            best = entry
    return best


@pytest.mark.parametrize("path", OLD_RECOVERY_BUNDLE + OLD_SYSTEM_BUNDLE)
def test_no_path_of_the_three_old_artifacts_is_lost(registry: dict[str, object], path: str) -> None:
    """Every path the old recovery and system bundles carried is in the one backup — the
    database is the special "db" piece (the first of the three files)."""
    assert _entry_covering(path, registry) is not None, f"{path} was in the old offsite backup and is in no entry"


def test_the_old_db_file_is_the_snapshots_db(registry: dict[str, object]) -> None:
    assert "db" in registry["special"]  # type: ignore[operator]


def test_what_the_system_bundle_carried_and_a_restore_must_not_write_is_kept_not_restored(
        registry: dict[str, object]) -> None:
    """SSH, UFW, systemd, the UID map, the helpers: kept for a rebuild, never laid out."""
    for path in ("/etc/ssh", "/etc/ufw/user.rules", "/etc/systemd", "/etc/passwd", "/usr/local/sbin",
                 "/etc/sudoers.d", "/etc/netplan", "/var/spool/cron/crontabs"):
        entry = _entry_covering(path, registry)
        assert entry is not None and entry["restore"] == "archive", (path, entry)


def test_the_rest_of_etc_vpn_bot_leaves_its_own_entries_and_not_state_out(tmp_path: Path) -> None:
    """/etc/vpn-bot as a whole was in the system bundle: what no entry of its own holds is
    kept — and claim.json and the rendered env files stay out."""
    from full_backup_fakes import make_source, take_backup

    source = make_source(tmp_path / "a")
    source.write("/etc/vpn-bot/operator-notes.txt", "kept\n", 0o600)
    source.write("/etc/vpn-bot/env/subscription.env", "SECRET=1\n", 0o640)
    import io
    import tarfile

    with tarfile.open(fileobj=io.BytesIO(take_backup(source)), mode="r:gz") as tar:
        manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
    by_path = {r["path"]: r["entry"] for r in manifest["files"]}
    assert by_path["/etc/vpn-bot/operator-notes.txt"] == "vpn_bot_etc"
    assert by_path["/etc/vpn-bot/totp.key"] == "totp_key" and by_path["/etc/vpn-bot/tls/privkey.pem"] == "tls"
    assert "/etc/vpn-bot/claim.json" not in by_path and "/etc/vpn-bot/env/subscription.env" not in by_path
    assert not any(p.startswith("/etc/vpn-bot/env") for p in by_path)


@pytest.mark.parametrize(("env", "paths"), [
    pytest.param("MTPROTO_MANAGED_SECRETS_PATH=/srv/mtproxy/managed-secrets.json\n",
                 ["/srv/mtproxy/managed-secrets.json"], id="its_own_path"),
    pytest.param("MTPROTO_MANAGED_DIR=/srv/mtp\n",
                 ["/srv/mtp/managed-secrets.json", "/srv/mtp/mtproxy.env"], id="under_a_moved_dir"),
    pytest.param("MTPROTO_CONFIG_DIR=/srv/mtproxy\n",
                 ["/srv/mtproxy/vpn-bot/managed-secrets.json", "/srv/mtproxy/vpn-bot/mtproxy.env"],
                 id="under_a_moved_config_dir"),
])
def test_mtproxys_managed_files_outside_the_registry_are_in_the_backup(tmp_path: Path, env: str,
                                                                        paths: list[str]) -> None:
    """The old recovery bundle carried MTProxy's managed secrets and env wherever .env put them
    (deploy/run-mtproxy-managed opens them to start the proxy): so does the one backup."""
    import io
    import tarfile

    from full_backup_fakes import make_source, take_backup

    source = make_source(tmp_path / "a")
    env_file = source.file("/opt/vpn-service/.env")
    env_file.write_text(env_file.read_text(encoding="utf-8") + env, encoding="utf-8")
    for path in paths:
        source.write(path, "kept\n", 0o600)
    with tarfile.open(fileobj=io.BytesIO(take_backup(source)), mode="r:gz") as tar:
        manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
    assert set(paths) <= {r["path"] for r in manifest["files"]}


def test_the_bots_copy_of_the_registry_is_the_helpers(registry: dict[str, object]) -> None:
    """services/full_backup.py keeps a copy of the registry (the bot inspects and converts
    backups without running the helper): it must be the helper's, entry for entry."""
    helper = [(e["key"], e["path"], e["kind"], e["restore"]) for e in _entries(registry)]
    assert list(fb.REGISTRY) == helper
    not_state = registry["not_state"]
    assert isinstance(not_state, dict)
    assert set(fb.NOT_STATE) == set(not_state)
    extra = registry["extra"]
    assert isinstance(extra, dict) and extra["key"] == fb.EXTRA_KEY and extra["restore"] == "archive"
    assert (registry["format"], registry["version"]) == (fb.FORMAT_NAME, fb.FORMAT_VERSION)
