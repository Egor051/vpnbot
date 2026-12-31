# Full backup, restore and moving to a new server

Moving the bot to a new host — or bringing it back after a dead one — needs **one command**,
`install.sh` on the new host; everything else happens in Telegram: **🧙 Setup wizard → 💾 Backup
and restore**.

🇷🇺 Russian version: [backup-restore.ru.md](backup-restore.ru.md)

## One backup, one file, one channel

Up to v3.5.1 two independent code paths sent backups, so a superadmin got **both formats**:

* `services/offsite_backup.py` (`offsite_backup_loop`, a task `main.py` started) sent **three**
  Fernet-encrypted files every `OFFSITE_BACKUP_INTERVAL`: the database
  (`vpnbot_backup_*.db.enc`), the recovery bundle (`vpnbot_recovery_*.tar.gz.enc`: `.env` + the
  protocols' configs) and the system bundle (`vpnbot_system_*.tar.gz.enc`: `/root/.acme.sh`,
  `/etc/vpn-bot`, nginx, systemd, …), and the panel's «💾 Бэкап БД» sent the same three to every
  admin. The process of the bot (not root) read the host, and none of the three could be restored
  but by `tar xzf` by hand.
* `FullBackupService.maybe_scheduled` (a scheduler of the wizard's idle loop) started the wizard's
  read-only `backup` run on the same interval and sent **one** file, `vpnbot_full_*.tar.gz.enc` —
  it only wrote an audit row, so the bot's log never showed it.

After v3.5.1 the **full snapshot is the only backup**: the offsite loop, its module and the panel's
old button are deleted (not switched off), the panel's «💾 Бэкап и восстановление» opens the
backup screen below, and every path the three old files carried is in the snapshot — restored, or
kept for a rebuild by hand (`tests/test_full_backup_registry.py` holds the list of the old three's
paths and fails when one of them is in no entry). The old three files still **restore**, one by
one (below). `OFFSITE_BACKUP_ENCRYPTION_KEY` and `OFFSITE_BACKUP_INTERVAL` work as before;
`OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` now adds to the kept part; the other old variables
(`OFFSITE_BACKUP_INCLUDE_CONFIGS`, `_ENV_PATH`, `_INCLUDE_SYSTEM`, `_SYSTEM_PATHS`,
`_SYSTEM_EXCLUDE`, `_SYSTEM_EXCLUDE_EXTRA`, `_INCLUDE_FULL`) are no longer read: left in `.env`,
they log one deprecation warning at start and change nothing.

## The full snapshot

Built by **root** — the setup wizard's read-only mode `backup`
(`scripts/wizard/vpn-bot-wizard-backup`) — from ONE registry, `REGISTRY` in
`scripts/wizard/vpn-bot-wizard-snapshot` (`vpn-bot-wizard-snapshot registry --json` prints it):

| Key | Path | On restore |
|---|---|---|
| `db` | `DB_PATH` | a **consistent snapshot** (the sqlite3 backup API, `quick_check`), never the file next to its WAL; migrated by `init_db.py` |
| `env` | `/opt/vpn-service/.env` | the backup's, but `BOT_TOKEN` and `TELEGRAM_API_BASE` stay this host's |
| `xray_config` | `/usr/local/etc/xray/config.json` | replace (REALITY keys, clients) |
| `hysteria` | `/etc/hysteria` | replace (config: the stats secret; the certificate; the masquerade mirror) |
| `danted` | `/etc/danted.conf` | replace |
| `nginx_confd` | `/etc/nginx/conf.d` | replace (the self-steal vhost) |
| `site` / `site_state` | `/var/www`, `/var/lib/vpn-bot-site` (with the schedule of the site, not the kept releases) | replace |
| `tls` | `/etc/vpn-bot/tls` | mirror |
| `acme` | `/root/.acme.sh` (logs left out) | replace — the ACME account, the certificates, acme.sh, the DNS hook |
| `cert_state` | `/var/lib/vpn-bot-cert` | replace |
| `acme_cron` | root's crontab: the `acme.sh --cron` line | merged — never the whole crontab, and only a line of the shape `acme.sh --install-cronjob` writes for `/root/.acme.sh` (a schedule, `acme.sh --cron --home …`, optional `--config-home`, `> /dev/null`) |
| `totp_key` | `/etc/vpn-bot/totp.key` | mirror |
| `rescue` | `/etc/vpn-bot/rescue` | mirror — the rescue bot's token, the superadmins and their TOTP secrets ([rescue-bot.md](rescue-bot.md)); the main bot switches it on after a restore |
| `relay_ssh` | `/etc/vpn-bot/relay_ssh` | mirror — the bot's key to the relay agents; their **pinned host keys** are `relays.host_key` in the database |
| `cf_token` | `/etc/vpn-bot/dns_failover` | mirror |
| `amnezia` | `/etc/amnezia` (`*.bak` left out) | replace — the WARP account and config, `out-warp-routes.list`, the AWG server config |
| `warp_split` / `warp_split_off` | `/etc/vpn-bot/warp-split.list`, `…/warp-split.disabled` | mirror |
| `uninstalled` | `/etc/vpn-bot/uninstalled` | mirror |
| `mtproto` | `/etc/mtproxy/vpn-bot` | replace |
| `protocols` | the manifest: `vpn-bot-protocol-install status`, the AWG/MTProto/WARP probes, versions | the installs |

*mirror* — the host ends up exactly as the backup (a file the backup does not have is removed);
*replace* — every file of the backup is written, others stay.

The database also holds the [texts for the users](user-texts.md): your own ones, the one before each and what is
hidden come back with it. A backup of an older version (schema 57 and below) goes through the migration, which writes the
texts its users read then: a restore resets nothing to the placeholders.

[The devices of the subscriptions](devices.md#what-is-stored) (`data/subscription.db`) are in no backup: they are written
down again as they come.

**Kept, never restored** (`archive`): what the old system bundle carried beyond the table above —
`/etc/nginx/nginx.conf`, `/etc/sysctl.d` and `/etc/sysctl.conf`, the UFW rules and
`/etc/default/ufw`, `/etc/fail2ban/jail.local`, `/etc/ssh` (the host's private keys left out),
`/root/.ssh/authorized_keys`, `/etc/systemd`, the crontabs and `/etc/cron.d`,
`/etc/logrotate.d`, `/etc/sudoers.d`, `/etc/passwd` and `/etc/group`, `/etc/netplan`,
`/usr/local/sbin`, `/etc/apt/sources.list.d`, the rest of `/etc/vpn-bot` — plus the paths of
`OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` (at most 32, absolute, never under `/proc`, `/sys`, `/dev`,
`/run`) and a protocol's config that `.env` puts outside the table (key `extra`). A restore never
lays them out: they are there for a rebuild by hand. They are best effort — a file over 2 MiB, a
part over 16 MiB or a snapshot that would pass the size limit drops them (each named in the
manifest's `skipped`), never the restorable entries.

**Which protocols.** The snapshot is built from the protocols **installed** on the host
(`vpn-bot-protocol-install status`, the AWG/MTProto/WARP probes; for a protocol the installer does
not know, its `*_ENABLED`). A config of an installed protocol that is missing is a **warning** — in
the manifest (`warnings`), in the run's log, in the bot's log — and the run still succeeds; the
config of a protocol that is not installed (removed) is skipped silently (a debug line in the run's
log, `not_installed` in the bot's log at debug level). MTProto is never shown in the bot's texts.

**Never** in a snapshot (`NOT_STATE`, each with its reason): `/etc/vpn-bot/claim.json`, the SSH host
private keys, the wizard's and the helpers' own state of THIS host (`/var/lib/vpn-bot-wizard`,
`-deploy`, `-host-check`, `-protocol-install`, the SSH port migration, the UFW dead-man), the
geo files `/var/lib/vpn-bot-geo` (the bot downloads them again), the per-service environment files `/etc/vpn-bot/env` (every deploy renders them from `.env`). SSH, UFW
and the network configuration are never restored. `tests/test_full_backup_registry.py` fails when
the code names a state path under `/etc/vpn-bot` or `/var/lib/vpn-bot*`, or a protocol's default
config path, that is in neither list.

### The format

A tar.gz: `FORMAT` (`vpnbot-full 2`), `manifest.json` (format, version, created, the host's name and
WAN IPv4 and the expected one, the **bot's id** — the number before `:` of the token, no secret —,
the commit, the database's sha256 / schema / counts, the superadmins, the protocols, every path with
its type, mode, owner **by name**, size and sha256, the protocols each entry belongs to; format 2
adds `expected` — the configs the installed protocols need —, `warnings`, `skipped`, `extras`),
`db/vpn.db`, `files/<path>`. The bot still reads format 1. The bot encrypts it
with **Fernet and `OFFSITE_BACKUP_ENCRYPTION_KEY`** — the key of every offsite artifact; Fernet's
HMAC is the signature: another key or one changed byte fails as a whole. File:
`vpnbot_full_<UTC>.tar.gz.enc`. A record beneath a link or a file of the snapshot (never built: the
helper does not follow links) is refused by the bot and by the helper — laid out, it would be written
through the link.

**Size.** A bot downloads at most **20 MB** from Telegram (`getFile`), so the snapshot is capped at
14 MiB compressed (encrypted: ~19 MB); a bigger one fails the run with the reason instead of being
cut. 8 MiB per file. The kept part goes first when the size is short (above) — compressed, or
before compression: a reader takes at most 96 MiB of members (the database, the restorable state
and the kept part together).

### Taking it

* **«📥 Скачать полный бэкап»** (TOTP `wizard_backup`): a run of `backup`; the snapshot goes into
  the bot's RuntimeDirectory (`/run/vpn-bot/full-backup/<run>.tar.gz`, tmpfs, 0600, the bot's
  user); the bot encrypts it, sends the file into this chat and removes the plaintext — whatever
  the outcome (an after-finish hook). The bot's user owns that directory, so root writes there
  only through directory fds opened with `O_NOFOLLOW` (the tmp file `O_EXCL`, its mode and owner
  set on its fd, the rename and the verify read relative to the fd): a name swapped for a
  symlink is never followed.
* **The offsite channel** — the only scheduled one: every `OFFSITE_BACKUP_INTERVAL` (needs the
  key; `0` switches it off) the wizard's idle loop starts a `backup` run when nothing else runs and
  sends **one** file to **every superadmin**; a failed attempt waits an hour. `schema_meta`
  `full_backup_last` / `full_backup_attempt` (the dashboard's «last backup» reads the former). The
  bot's log names the run's warnings. Without the wizard's helpers on the host the bot says so in
  its log at start: no scheduled backup can run there.

Audit: `full_backup_sent` (entity `wizard`).

## Restore

**«♻️ Восстановить из бэкапа»** (TOTP `wizard_restore`) — on a **fresh install after its claim**
or on a working one:

1. Send the file as a document (≤ 20 MB). The bot decrypts it with this host's key; a fresh install
   has none, so it asks for the key — **that message is deleted the moment it is read** — and keeps
   the encrypted upload in memory for 15 minutes.
2. The bot checks it as the helper will (`services/full_backup.py` `inspect`): **refused** —
   another key or a damaged file, older than 30 days, not a backup at all, a format newer than this
   bot reads, a database schema newer than
   `CURRENT_SCHEMA_VERSION`, **another bot** (its id differs from this token's: a revoked token of
   the same bot keeps the id). It shows when and where the backup was taken, the counts, the
   protocols, the superadmins after the restore — and warns when **you** are not one of them.
3. The plaintext is staged for root (`/run/vpn-bot/restore/upload.tar.gz`, 0600) and the run
   `restore` (`digest` = its sha256's first 16 hex) makes **the plan**: the upload taken into the
   run's directory (root 0700 — the bot's RuntimeDirectory goes when the bot stops) and checked
   again; what is replaced / created / removed by path, `.env`'s keys that change (names only), the
   protocols `vpn-bot-protocol-install` will install, the schema `vN → vM`, the superadmins, the
   SOCKS5 accounts, the IP change that follows. Blocking findings stop here.
4. **«✅ Применить»** (TOTP again) — apply, with a **dead-man** (`systemd-run --on-active=3500`,
   re-armed for verify): the bot is down while it runs, and a unit that dies is rolled back by the
   timer.

| Step | What |
|---|---|
| `rst_snapshot` | THIS host's own full snapshot — the rollback's source |
| `rst_stop` | `vpn-bot`, `vpn-bot-subscription`, `vpnbot-hy2-auth` stopped (a detached run: the wizard's unit) |
| `rst_files` | the service accounts the files name (`vpn-bot`, `hysteria` — exactly as the installer creates them), every entry laid out (atomic per file, mode, owner by name); the claim **closed** |
| `rst_db` | the database replaced (the old one kept), `init_db.py` (the migration), the wizard's runs of THIS host carried over (their status files are here; ids never go back), `vpn-bot-db-perms` |
| `rst_protocols` | `vpn-bot-protocol-install plan / apply / verify` of every protocol the backup has and this host has not — the restored config is **kept** (same REALITY keys, same clients) |
| `rst_accounts` | the SOCKS5 Linux accounts of the active accesses, with their passwords from the database |
| `rst_start` | the owners again, acme.sh's `--cron` line, `vpn-bot-cert deploy --all`, the protocols' units, the bot |

**Verify**: the bot active on the current schema, every restored protocol's verify, then the
**self-check** (its items in the report). Green: the installs committed, the dead-man disarmed,
the uploaded snapshot removed. **Rollback** (a failed step, a failed verify, the dead-man): the
journal backwards — the protocols this run installed rolled back by their installer, the accounts
and service accounts removed, the cron line removed, THIS host's snapshot laid back and every path
the restore created removed, the old database back, the claim back, the units started as they were.

**Superadmins** after a restore are the backup's (`ADMIN_IDS` of its `.env` ∪ its
`claimed_superadmins`); the pending claim is closed. **Protocols without an install engine** (AWG,
MTProto): their configuration is restored, their `*_ENABLED` is set to `false` until they are
installed by hand; **WARP**: its account and config are restored, the interface needs amneziawg.

After a success the bot converges UFW to the restored module set (`vpn-bot-ufw-apply apply`, as after
«📦 Установить») — a line in the report.

Audit: `restore_uploaded`, `restore_applied` (entity `wizard`), `restore_relays_repointed` (`relay`).

### An old file (v3.5.1 and earlier)

Each of the three old files is accepted alone (`services/backup_legacy.py`): the bot decrypts it with
the key, checks it (an SQLite database; a tar.gz whose `MANIFEST.json` names its files with their
sha256) and converts it into a **partial** snapshot (`legacy` in its manifest) — and says, before
the plan, exactly what it restores:

| File | Restores | Never |
|---|---|---|
| `vpnbot_backup_*.db.enc` | the database (its schema migrated) | `.env`, the files |
| `vpnbot_recovery_*.tar.gz.enc` | `.env` — whatever its name was (`OFFSITE_BACKUP_ENV_PATH`); `BOT_TOKEN`, `TELEGRAM_API_BASE` and `DB_PATH` stay this host's — the protocols' configs | the database |
| `vpnbot_system_*.tar.gz.enc` | the certificate and the ACME account, acme.sh's cron line, `/etc/vpn-bot` (TOTP, the relays' key, the Cloudflare token, WARP split), nginx's vhosts, the decoy site, `/etc/amnezia`, `/etc/hysteria`, `/etc/danted.conf` | the database, `.env`; sshd, systemd, crontabs, UFW, fail2ban, sysctl, `/etc/passwd` — kept in the converted backup, listed, never laid out |

A partial restore **removes nothing**: *mirror* entries are written like *replace*, the files the old
file did not carry stay as they are, and a file it carried keeps this host's mode and owner where
this host has it (the old bundles recorded no owner); a file new here is root's, except
`/etc/hysteria` — hysteria's, as its service reads it. What an old file carried that the restore
never writes (`/etc/vpn-bot/claim.json`, the per-service env files) is listed as dropped. The
database file alone carries no bot id: the plan warns that it cannot tell whether it is this bot's.
A converted file is not in root's store of this host's snapshots, so — like a snapshot from another
host — it is restored only where root staged it (the api-root model, the default; see «Trust
model» below).

## Moving to a new server

1. On the new host: `sudo bash install.sh` with **the same bot's token** (or a new token of the same
   bot); the claim link.
2. **Stop the bot on the old host** if it still runs: two hosts polling one token take turns.
3. **🧙 Мастер → 💾 Бэкап и восстановление → ♻️ Восстановить из бэкапа**, the latest
   `vpnbot_full_*.tar.gz.enc`, its key.
4. The restore's plan says **«Then: 🌐 Смена IP old → new starts by itself»** when the backup's
   address is not this host's. Once the restore succeeded and its unit is gone, the bot starts
   [«🌐 Смена IP»](ip-change.md) confirmed (the restore's confirmation covers it): `.env`, the WARP
   route, the bot's A records, the failover set, checked from outside through a relay's agent.
5. Then every enabled relay with an agent is
   asked to `apply` its own target and ports again: it resolves the moved name now instead of on
   its 5-minute timer. The result per relay goes to the chat. The relays reach the new host because
   the bot's key (`relay_ssh`) and their pinned host keys came with the backup and their input
   filter does not restrict SSH by source.

The drift detector keeps quiet while a restore and its IP change are under way (`schema_meta`
`restore_chain`).

## CI

Two jobs of `.github/workflows/ci.yml`, two runners: **setup-e2e** (install.sh, the claim, the first
setup — VLESS REALITY + Hysteria2 —, then two keys through the bot's own dialog and «📥 Скачать полный
бэкап» through the mock Bot API) keeps the encrypted backup, its key, the keys' rows and links and the
configs' sha256 as an artifact; **restore-e2e** (`tests/e2e/run_restore_e2e.sh`) takes it to a CLEAN VM:
`install.sh` with another token of the same bot, the claim, «♻️ Восстановить из бэкапа» (the file, the key
— its message must be deleted —, the plan, «✅ Применить»), with the network closed for root. Then: the
keys (the database rows) and their links — rendered again by the bot — are the source's **byte for
byte**, the configs too, the units active, the self-check without a red item, no secret in a log.

Tests: `tests/test_full_backup_registry.py` (the registry; no path of the old three files lost),
`tests/test_full_backup_restore.py` (the helpers on two fake hosts: the move, every refusal, a failure
half way rolled back, the migration of an older schema), `tests/test_full_backup_service.py` (the
bot's part), `tests/test_backup_single_channel.py` (one run sends one file; no second scheduler),
`tests/test_backup_legacy.py` (each old file restored; the protocols' configs skipped or warned).

## Limits

* A reboot in the middle of an apply drops the transient dead-man: the host stays half restored
  until «♻️» runs again (the run's journal and both snapshots are kept in
  `/var/lib/vpn-bot-wizard/backups/<run>/`).
* The installed protocol versions are the installer's pins, not the backup's (the plan warns when
  they differ).
* A backup of another bot is refused; moving users to a new bot is not a restore.
* **Trust model: only a snapshot root made or staged itself is restored (audit Z05-008).** A
  restore runs as root and lays out what the snapshot holds, including what root later executes
  (`/root/.acme.sh`, its cron line, `.env`). The «💾 Полный бэкап» mode (root) keeps its own copy of
  every snapshot it makes in `/var/lib/vpn-bot-wizard/snapshots/` (root `0700`, each copy `0600`,
  named by its sha256) and records the sha256 in `manifest.json` there (root `0600`); the newest 3
  are kept. The restore takes the snapshot **by ID** — the digest the bot announces — from that
  store and checks it against the manifest; the bot's decrypted upload is then only removed, never
  read. A snapshot the store does not hold (made on another host, or older than the newest 3) is
  restored from the bot's upload **only when root staged it**: the upload and
  `/run/vpn-bot/restore` must belong to root, which they do exactly when the bot itself runs as
  root (the api-root model, the default — there the bot already is root, and the move to a new
  server works as above). In the helper-nonroot model the bot's user owns the upload, so such a
  snapshot is refused ("only this host's own snapshots are restored") and the bot's user can never
  have root lay content it crafted over the host. To move a helper-nonroot server, restore on a host
  installed in the default model, or run the restore there as root.
