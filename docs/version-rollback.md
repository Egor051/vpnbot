# Rolling back a version

«🧙 Мастер настройки → ↩️ Откатить версию» takes the main server back to the version a deploy
backup was taken from. A relay goes back to its previous release from its card
(«↩️ Откатить релиз», [relay.md](relay.md#rolling-a-relay-back)). Both use the deploy's own
mechanism — nothing new runs as root that a deploy and its rollback did not already do.

🇷🇺 Russian version: [version-rollback.ru.md](version-rollback.ru.md)

## What a deploy backup holds

Every real deploy takes a backup into `/var/backups/vpn-bot/` before it changes anything:
`backup-<tag>-<YYYYmmddTHHMMSS>.tar.gz` — the database (a consistent `sqlite3 .backup`),
`vpn-bot.service` and the hy2-auth unit, `.env`, the Xray and AWG configs, the MTProxy dir and
every host file the deploy may touch. `<tag>` is the commit the deploy was **going to**; the
archive holds the version that ran **before** it.

Next to it, from this release on, `backup-<tag>-<ts>.meta` (0600, rotated with it):

```
version=1
kind=deploy            # deploy | rollback (the backup a version rollback takes first)
prev_sha=<40 hex>      # the version the archive holds
schema=<n>             # the schema_version of its database
target=<tag>
created=<UTC ISO-8601>
```

A backup older than the `.meta` is still listed: its version is HEAD in the checkout's git reflog
just **before** the archive's time (the backup is taken right before the tree moves); its schema
is read from the database inside it. A backup older than the reflog (90 days by default) has an
unknown version and cannot be taken. The last 10 backups are kept (`BACKUP_KEEP`).

`.venv.prev` exists only while a deploy runs (DEPLOY OK removes it, a rollback moves it back), so
a version rollback rebuilds the venv from the target's `requirements.txt` + `constraints.txt` —
the live venv is snapshotted to `.venv.prev` first, and a failure puts it back from disk. A `.venv`
that is gone or damaged does not stop the rollback: it is built anew, and there is nothing to put
back then.

## The database: kept, or back to the backup's time

| The target's `CURRENT_SCHEMA_VERSION` | The database |
|---|---|
| equal to the live `schema_version` | **kept** — the old code reads today's data; nothing is lost |
| lower | **restored from the backup**, with the files that mirror it (`.env`, the Xray / AWG configs, the MTProxy dir): every record written after the backup's time — keys, users, payments, settings — is **lost**. The plan says so, with the backup's exact time |
| higher | refused — not a rollback |

A lower schema needs a backup whose database is at exactly the target's schema; anything else is
refused (`schema_mismatch`). A protocol removed from the host since the backup does not get its
config back.

## What it does not touch

Host files (`MANAGED_HOST_FILES`: sshd drop-ins, the SSH port, UFW, sysctl, journald, …) and the
helpers in `/usr/local/sbin` stay at the current version — the deploy's own rollback leaves them too,
and an old SSH drop-in put back days later could lock the operator out. The next deploy re-syncs
them. No unit other than `vpn-bot.service` and the hy2-auth unit is installed.

## From the bot

1. «↩️ Откатить версию» (TOTP `wizard_rollback`) starts a run with no archive: its plan is the
   **list** — every deploy backup, newest first, with its time, version and commit subject, its
   schema, and what happens to the database («база сохраняется» / «база откатится к <time>: более
   новые записи пропадут»); a backup that cannot be taken says why. The run ends there.
2. A button per backup the rollback may take starts the run of THAT backup. Its plan is deploy.sh's
   `ROLLBACK PLAN` (the commits undone, the database's fate, the unit's diff) and, when the database
   goes back, **⚠️ Потеря данных** with the backup's exact time in UTC.
3. «✅ Применить» (TOTP again unless elevated): `ROLLBACK_ARCHIVE=<backup> redeploy.sh` in the
   wizard's own unit — deploy.sh stops and restarts the bot, the run goes on, the restarted bot
   reports it with the deploy's steps. apply refuses when the archive or HEAD changed since the plan.

## By hand

```bash
sudo ROLLBACK_LIST=1 bash /opt/vpn-service/scripts/deploy.sh
```

```bash
sudo CHECK=1 ROLLBACK_ARCHIVE=backup-<tag>-<ts>.tar.gz bash /opt/vpn-service/scripts/redeploy.sh
```

```bash
sudo ROLLBACK_ARCHIVE=backup-<tag>-<ts>.tar.gz bash /opt/vpn-service/scripts/redeploy.sh
```

With `ROLLBACK_ARCHIVE` redeploy.sh does not fetch: it runs HEAD's deploy.sh (the code that wrote
the backups), never the network's.

## How deploy.sh does it

Phase 1 (read-only): the archive (a bare name in `BACKUP_DIR`, a readable tar.gz holding
`vpn-bot.service`), its facts and the verdict above, a clean tree on local `main`, disk space, the
privilege model (the archive's unit against the installed one), the unit pre-state, then the plan.
No fetch and no test gate (`[deploy:skip tests]` — the version ran on this host).

Phase 2 is the deploy's shape, through the deploy's functions: the bot stopped, a backup of the
CURRENT state (with its `.meta`, `kind=rollback`) — from here any failure is `rollback()` back to the
version that ran —, the tree to the target on local `main`, the venv, the restore from the chosen
archive through the one extraction into `/` (`restore_archive_into_root`, `--no-overwrite-dir`), the
DB ownership and the restore canary, `daemon-reload`, the data plane when a config changed
(`dataplane_after_restore`, the WARP reapply of `rollback()`), the start and health poll
(`bot_start_health_poll`), the unit regression, the schema gate (the target's schema), the sidecars,
the log scan (`post_start_log_scan`). Success: `===== ROLLBACK OK =====`.

## The rollback drill (CI)

The `rollback-drill-e2e` job of `.github/workflows/ci.yml` runs `tests/e2e/run_rollback_drill_e2e.sh`
on a real ubuntu-24.04 VM: install.sh of the commit under test (A); a deploy of B = A + a build that
refuses to start breaks in the health poll and deploy.sh rolls back — the tree, the venv and the bot
are A's again, the bot stays up and answers, the database is the same; then B without the break
(DEPLOY OK) and «↩️ Откатить версию» through the wizard's launcher back to A, the database kept.
B carries only a handful of the tests: Phase 1 runs in full, its pytest on those (origin is a directory, not GitHub, so
CI has no verdict), and the drill fails when Phase 1 counts 200 or more. The whole suite is the job `tests`. The last
phase plays GitHub on loopback (`tests/e2e/mock_github_api.py`): while «CI runs», the deploy of C stops with
`ci_pending`; once it is «green», the suite is skipped, the smoke and the migration of a copy of the database run,
DEPLOY OK. Both are timed on one CPU there.

Some GitHub-hosted runners carry `/etc/systemd/resolved.conf.d/90-egress-proxy.conf` from their own
egress-proxy setup; its `DNS=` beats the repo's `10-vpn-bot.conf`, and Phase 1 rightly reports it
BEATEN. That is the runner's state, not the bot's: like the runner's sudoers files, the drill puts this
one file aside first (systemd-resolved restarted, pip's index and `github.com` must still resolve) and
back at exit — `tests/e2e/runner_resolved.sh`; the job gives a runner without it the same file, so
every run takes the same path. Nothing changes for a server: the host check knows no such file.
