# Production Operations Runbook

Operational procedures for running the bot in production: pre-deploy checks, health
checks, backup/restore, per-backend degraded recovery, rollback, and manual verification.

## Pre-deploy checklist

- `.env` exists, is not committed, and is readable only by the service operator/root.
- `DB_PATH` parent and `LOG_DIR` exist and are not world-readable.
- The installed systemd unit matches `deploy/vpn-bot.service`. In the default root+api configuration: `User=root`, `Group=root`, `ProtectSystem=false`, `RuntimeDirectory=vpn-bot`, `BOT_LOCK_PATH=/run/vpn-bot/vpn-bot.lock`.
- For root+api mode: `PRIVILEGE_HELPERS_ENABLED=false` (or absent), `XRAY_APPLY_MODE=api`, `XRAY_INBOUND_TAG` set, `XRAY_STATS_SERVER` pointing to the Xray API address. For non-root helper mode: `PRIVILEGE_HELPERS_ENABLED=true`, helper paths point to `/usr/local/sbin/vpn-bot-*`, and `/etc/sudoers.d/vpn-bot` validates with `visudo -cf`.
- `python deploy/check-nonroot-helper-mode.py` passes before the service restart (non-root mode).
- Xray config exists at `XRAY_CONFIG_PATH` and validates before the bot writes to it.
- AWG config/interface exist if AWG keys will be issued.
- Firewall rules are known before opening VPN ports.
- Backup destination exists and backup files are not world-readable.
- Code, deploy files, and `.venv` are not writable by `vpn-bot` or other untrusted users.
- If managed MTProto is enabled, `vpn-bot.service` does not have `ReadWritePaths=/etc/systemd/system`; the MTProxy wrapper/drop-in were installed manually and contain no raw secrets.
- If managed MTProto is enabled, `/etc/mtproxy/vpn-bot/managed-secrets.json`, `/etc/mtproxy/vpn-bot/mtproxy.env`, and `/etc/mtproxy/vpn-bot/backups/*` are readable only by root/service operators.

**Deploy entry point.** Deploy `origin/main` with the single wrapper — inspect first, then
deploy:

```bash
sudo CHECK=1 bash scripts/redeploy.sh    # read-only Phase 1 (PHASE1_ONLY=1) — read the report
sudo bash scripts/redeploy.sh            # deploy
```

`redeploy.sh` fetches `origin/main`, re-executes itself as `origin/main`'s copy when the
checkout's copy differs ([below](#which-copy-of-redeploysh-runs)), runs `deploy.sh`
from tip-of-main detached under systemd, and (in Phase 2) refreshes the out-of-repo
`/usr/local/sbin` helpers automatically.
Run mutating deploys in a low-traffic window — see [Rollback after a bad
deploy](#rollback-after-a-bad-deploy) for why. Details in the [README Deploy
section](../README.md).

**The live checkout is always on local `main`.** Phase 2 advances the tree with
`git checkout -f -B main <sha>`, where `<sha>` is the commit `origin/main` pointed at right after
Phase 1's fetch — the commit Phase 1 tested, even if `origin/main` has moved since (a wizard «plan»
or a `CHECK=1` run fetches too) — and a rollback puts it back with
`git checkout -f -B main <PREV_SHA>`. It used to run `git reset --hard origin/main`, which moves
*whatever* branch is checked out: a host left on a feature branch had that branch rewritten to
the tip of `main` on every deploy, and `git status` named a branch the host was not running.
When the checkout already sits at `origin/main`, the no-op run (no `FORCE`) still moves it onto
`main` — the same commit, so no file changes and nothing is restarted. Phase 1 prints a `WARN`
(and the `PHASE1_ONLY` report a `branch :` line) when the checkout is on another branch or a
detached HEAD; a real deploy stops before any mutation while another worktree has `main`
checked out. The branch the checkout was on is left where it is.

**Merged local branches are cleaned up after a successful deploy (both roles).** Once the deploy
is certain (after DEPLOY OK can no longer roll back), every local branch
`git for-each-ref --merged origin/main refs/heads/` lists — except the one the checkout is on and
`main` — is deleted when its commit is an **ancestor of `origin/main`**: checked again right
before (`git merge-base --is-ancestor <sha> origin/main`), then
`git update-ref -d refs/heads/<name> <sha>`, which refuses when the branch moved since it was
listed, then `git config --remove-section branch.<name>`. A branch with a commit `origin/main`
lacks is never touched (**never `-D`**). Kept as well: a branch in use — checked out in another
worktree, or under a rebase or bisect in any worktree — and a symbolic branch ref (update-ref
would delete its target). Not
`git branch -d`: it judges a branch by its upstream, and the deploy fetches only `main`, so
`origin/<name>` is a stale remote-tracking ref the local branch is "ahead" of — on 2026-11-16 that
kept 10 of 13 merged branches on the main server. Not `git branch --merged` either: on a detached
HEAD (a relay, always) it also prints `(HEAD detached at <sha>)`. Every refusal is only a `WARN`.
Each deletion is logged as `merged branch: Deleted branch <name> (was <sha>)`; DEPLOY OK carries
`merged branches : N deleted …, M kept …`. To get one back:

```bash
git -C /opt/vpn-service branch <name> <sha>
```

**The new venv must build a TLS context before the bot starts on it.** Right after
`pip install` + `pip check`, Phase 2 runs
`ssl.create_default_context(cafile=certifi.where())` in the prod venv — what aiogram's
`AiohttpSession` does on its first request. After PR #269 the new bot died on start with
`FileNotFoundError` on `certifi/cacert.pem`, looped and was rolled back; `pip check` cannot see
such a fault. The deps go into the live venv after `vpn-bot` is stopped, so a failure leaves
through the normal rollback (`.venv` ← `.venv.prev`, tree → `PREV_SHA`) and the bot is never
started on that venv. The `PHASE1_ONLY` report shows the same probe on the current venv
(informational), `DEPLOY OK` its result on the new one (`ssl/certifi : OK — <cafile>`).

**Gate bypasses and tuning knobs.** `deploy.sh` runs under `systemd-run`, which starts it with a
fresh environment, so its knobs go on the wrapper's command line — after `sudo`, whose
environment reset would otherwise drop them:

```bash
sudo ALLOW_BACKEND_CONFIG_DRIFT=1 bash scripts/redeploy.sh
sudo CHECK=1 SCHEMA_WAIT_TIMEOUT=180 bash scripts/redeploy.sh
```

The wrapper forwards an explicit allowlist (`DEPLOY_ENV_PASSTHROUGH` in `scripts/redeploy.sh`):
every `ALLOW_*` gate bypass `deploy.sh` reads, plus `SCHEMA_WAIT_TIMEOUT`,
`HY2_AUTH_BIND_TIMEOUT` and `DEPLOY_REF` (the revision a relay deploys), each only when set and
non-empty — never the whole environment. The
`deploy.sh env:` line of the output lists what was forwarded (`deploy.sh env: PHASE1_ONLY=1
ALLOW_BACKEND_CONFIG_DRIFT=1`), so the `CHECK=1` report already shows the flag will reach Phase 2
as well. An `ALLOW_*` outside the allowlist — a typo, or a new `deploy.sh` flag nobody added —
stops the wrapper before it fetches or launches anything and prints the accepted names.

`PHASE1_ONLY` and `ROLLBACK_LIST` are `deploy.sh`'s own read-only modes, not the wrapper's knobs:
set on its command line (to anything but `0`) they are refused just as early, with the command
to use instead — `CHECK=1` for the read-only Phase 1, `sudo ROLLBACK_LIST=1 bash scripts/deploy.sh`
for the backup list. They used to be dropped without a word, so `PHASE1_ONLY=1 bash
scripts/redeploy.sh`, meant as a look, ran a full production deploy.

The wrapper also refuses to run while `vpn-bot-deploy` is active (or starting/stopping): a second
run used to overwrite the `deploy.sh` the running one was still reading. It writes `deploy.sh` to
`/run/vpn-bot-redeploy/deploy.sh` (a root-only directory; formerly the predictable
`/tmp/deploy.sh`) as a new file renamed over the old one, never rewritten in place.

### Which copy of `redeploy.sh` runs

`deploy.sh` has always come from `origin/main`, but the `redeploy.sh` that ran was the copy in
the checkout. On a host whose tree lags behind `origin/main` (a relay on a release tag, any host
not deployed for a while) that copy is older, and a name added to `DEPLOY_ENV_PASSTHROUGH` since
was dropped without a word. Only an unknown `ALLOW_*` is refused; other names are not checked at
all. Measured on a relay on 2026-11-16: checkout at `1a87f67`,
`sudo DEPLOY_REF=main bash scripts/redeploy.sh` printed `deploy.sh env: <none>`, while `CHECK=1`
got through in the same run (`PHASE1_ONLY=1`).

Now, right after the fetch, the wrapper compares its own file byte for byte with
`git show origin/main:scripts/redeploy.sh`. When they differ, it writes `origin/main`'s copy to a
private temp file (`mktemp`, mode 0700) and `exec`s it with the same arguments and environment.
The output shows one line, then that copy's whole run, including its own fetch:

```text
redeploy: fetching origin/main
redeploy: re-exec from origin/main (<sha>)
redeploy: fetching origin/main
redeploy: host HEAD=1a87f67  origin/main=<sha>
…
redeploy:   deploy.sh env: DEPLOY_REF=main
```

The second run carries `REDEPLOY_REEXEC=1` and never re-executes again, even if a push lands
between the two fetches. It deletes its temp file as it starts. When the copies match (the main
server right after a deploy), nothing is printed and nothing changes. When `origin/main`'s copy
cannot be used (the path is missing there, `git show` fails, the file is empty or does not
parse), the wrapper prints two `redeploy: WARN:` lines and goes on with the checkout's copy, as
before. Check the `deploy.sh env:` line in that case.

Two cases still run the checkout's copy, and in both you run `origin/main`'s copy by hand:

- **A checkout from before this change** has no re-exec at all. That is the relay above. Once
  one deploy brings this change into the checkout, the wrapper takes care of it.
- **The unknown-`ALLOW_*` refusal** runs before the root guard and the fetch, so the checkout's
  copy decides it. An `ALLOW_*` that `origin/main` gained after the checkout's commit is refused
  as unknown.

```bash
sudo git -C /opt/vpn-service fetch origin main
```

```bash
sudo git -C /opt/vpn-service show origin/main:scripts/redeploy.sh | sudo tee /root/redeploy-main.sh > /dev/null
```

```bash
sudo CHECK=1 DEPLOY_REF=main bash /root/redeploy-main.sh
```

Put the knobs on the last line as you would for `scripts/redeploy.sh`. That copy matches
`origin/main`, so it runs as it is; it changes into `APP_DIR` itself.

The last resort, when no copy of the wrapper can forward a flag: run `deploy.sh` by hand with the
flag on the `systemd-run … env ALLOW_X=1 bash -c "bash $DEPLOY_SH …"` line (README,
"no-wrapper fallback").

### The deploy restarts the sidecar units too

`vpn-bot.service` is not the only process running the deployed checkout. Two more units run
the same tree from their own systemd units, each holding the code in memory:

| Unit (name resolved from) | Package it runs |
|---|---|
| `vpn-bot-subscription.service` (`SUBSCRIPTION_UNIT`) | `subscription_server/` — `GET /sub/{token}` |
| `vpnbot-hy2-auth.service` (`HYSTERIA2_AUTH_SERVICE_NAME` in `.env`) | `hy2_auth/` — Hysteria2 HTTP auth |

Phase 2 used to restart the bot only, so a PR touching `subscription_server/`, `hy2_auth/`,
`services/key_bundles.py` or the shared link formatters shipped **half-deployed**: the bot
served the new code, a sidecar kept serving the old one out of memory, and the deploy report
was green about it. Not hypothetical — PR #281 landed at 13:56 on 2026-08-08 and the
subscription endpoint kept returning the previous link order, without preference marks, until
an unrelated host reboot at 15:20 happened to restart it.

**There is no manual restart step after a deploy any more.** Phase 2 restarts these units
itself, right after `vpn-bot` is confirmed active and the shared-WAL [DB ownership
gate](#shared-wal-db-ownership-vpn-bot-db-perms) has passed — they open the same `vpn.db`, and
a restart on a wrong-owner DB is exactly the restart that turns that latent fault into
`unable to open database file`.

The rules, deliberately narrow:

- **Pre-state decides.** The state each unit was in is snapshotted in Phase 1, before any
  mutation. Only a unit that was **active** as the deploy found it is restarted.
- **Not installed → skipped, never an error.** Both units are drift-installed by hand and the
  deploy still does **not** install, enable or start either of them. A host running neither is
  a normal host — the protocols are modular.
- **Inactive → left inactive.** The deploy never starts something the operator had stopped.
- **Fatal in exactly one case:** active before the deploy, and not back to `active` after the
  restart. That is a regression this deploy caused, so it leaves through the normal rollback
  path. Everything else stays informational — including a port that does not answer while the
  unit itself is active.
- **The port gets its bind window first.** Both units are `Type=simple`: `active` as soon as
  the process starts, the socket held only later. So the post-restart port check re-tests
  before it says anything — every 2 s for up to `SUBSCRIPTION_BIND_WAIT` (default 30 s; the
  endpoint needs ~20 s) and every second for up to `HY2_AUTH_BIND_TIMEOUT` (default 20 s;
  hy2-auth needs ~2 s) — and reports the measured time, e.g. `listening on 127.0.0.1:8444
  (bound after 2s)`. A port still closed after that is a warn line naming the window
  (`NOT listening on 127.0.0.1:8444 within 20s`), never a rollback.
- **Every unit gets a report line** — `restarted` / `skipped (was inactive)` /
  `skipped (absent)` — in both the `PHASE1_ONLY` report and the final `DEPLOY OK` block, so a
  half-deployed host is visible instead of silent.
- **A rollback restarts them again.** A rollback after this step — a log-scan hit, a failing PR
  hook, the second sidecar not coming back after the first did — restarts exactly the units the
  deploy restarted (never an absent or inactive one), once the tree, the venv and the DB are
  back and `vpn-bot` is started, with the same checks and bind windows. One that does not come
  back is a `!!! SIDECAR NOT RESTORED … MANUAL ACTION REQUIRED` line in the `ROLLBACK REPORT` —
  no second rollback, no retry.

> ⏱️ **Restarting `vpnbot-hy2-auth` rejects new Hysteria2 handshakes for a few seconds.** The
> endpoint is deliberately **fail-closed** (`hysteria-server` gets `ok: false`, never a 5xx,
> when the answer cannot be produced), so every handshake arriving while it restarts is
> refused and the client retries. Established sessions are unaffected; only new connections in
> that window are. One more reason to run mutating deploys in a low-traffic window — the
> bigger one is the [rollback data window](#rollback-after-a-bad-deploy).

## General bot health check

```bash
cd /opt/vpn-service
python deploy/check-nonroot-helper-mode.py
sudo systemctl status vpn-bot --no-pager
sudo systemctl status vpnbot-hy2-auth hysteria-server --no-pager  # if Hysteria2 is enabled
sudo journalctl -u vpn-bot -n 100 --no-pager
sqlite3 /opt/vpn-service/data/vpn.db "PRAGMA quick_check;"
.venv/bin/python -m compileall .
.venv/bin/python -m pytest
```

## Healthcheck tool — preflight, postflight, and admin diagnostics

> ⚠️ **Note:** `deploy/check-nonroot-helper-mode.py` is designed for the **non-root
> privilege-helper deployment model** (`User=vpn-bot` + `PRIVILEGE_HELPERS_ENABLED=true`). If
> you are running the **root+api mode** (`User=root` + `XRAY_APPLY_MODE=api`), this checker
> will report `FAIL: User=root` — that is expected and correct for root deployment. Skip this
> checker in root mode; use `systemctl status vpn-bot` and the bot's admin diagnostics panel
> instead.

`deploy/check-nonroot-helper-mode.py` is the **mandatory preflight and postflight** tool for
the non-root privilege-separated deployment. Run it before and after every deploy.

**Human-readable output (default):**

```bash
cd /opt/vpn-service
python deploy/check-nonroot-helper-mode.py
```

Exit codes:
- `0` — all checks passed (warnings are informational, not failures)
- `1` — one or more checks failed; address failures before starting or restarting the service

**Machine-readable JSON output (for automation/CI):**

```bash
python deploy/check-nonroot-helper-mode.py --json
```

JSON format: `{"overall": "ok|warning|failed", "failures": N, "warnings": N, "checks": [{"status": "ok|warning|failed", "message": "..."}]}`

**Pre-start mode (default — before `systemctl start vpn-bot`):**

```bash
python deploy/check-nonroot-helper-mode.py --mode pre-start
```

In `pre-start` mode, `/run/vpn-bot` absence is expected (systemd creates the
`RuntimeDirectory` when the service starts) and will produce a warning, not a failure.

**Post-start mode (after `systemctl start vpn-bot`):**

```bash
python deploy/check-nonroot-helper-mode.py --mode post-start
```

In `post-start` mode, `/run/vpn-bot` must exist and be writable by `vpn-bot`. Absence is a
failure.

**What the checker validates:**

- `vpn-bot.service` contains `User=vpn-bot`, `Group=vpn-bot`, `RuntimeDirectory=vpn-bot`, `RuntimeDirectoryMode=0700`, `ProtectSystem=strict`
- `vpn-bot.service` does not contain `User=root`, `Group=root`, `NoNewPrivileges=true`
- `/etc/sudoers.d/vpn-bot` is root:root 0440, grants the 4 fixed core helpers (and, when the WARP module is enabled, its `vpn-bot-warp-*` / `vpn-bot-warp-split-*` helpers), no broad grants (`NOPASSWD: ALL`, `ALL=(ALL) ALL`, or any `= [(runas)] [TAG:] ALL`, however it is spaced: `NOPASSWD:ALL` counts too)
- Helper binaries are root:root 0755
- `/opt/vpn-service`, `.venv`, `deploy` are not writable by `vpn-bot`
- `/run/vpn-bot` existence and writability (mode-dependent)
- `.env` is not world-readable and is readable by `vpn-bot`
- SQLite `PRAGMA quick_check`
- Xray config syntax test (`xray run -test -config`)
- AWG config strip (`awg-quick strip`)
- MTProxy managed files readable and structurally valid JSON
- `sudo -n <helper> status` calls succeed (verifies sudoers grants work end-to-end). Run as root (the deploy does), the check asks `sudo -n -l -U vpn-bot <helper> status` instead: root may run any helper, so only the bot user's grant tells anything
- `systemctl is-active` for: `vpn-bot`, `xray`, `awg-quick@awg0`, `danted`, `mtproxy`

**Admin diagnostics in the bot (on-demand):**

Open the admin panel in Telegram → *📊 Мониторинг* → *Диагностика backend*. This runs a live read-only health
check and shows:

```
Diagnostics  OK
2026-05-12 10:30:00 UTC

✓ Non-root OK (uid=1001)
✓ PRIVILEGE_HELPERS_ENABLED=true
✓ Xray: OK
✓ AWG: OK
✓ Hysteria2: OK        (shown when HYSTERIA2_ENABLED; data-plane liveness, never gates keys)
✓ SOCKS5: OK
✓ MTProto: OK
✓ SQLite PRAGMA quick_check: ok
✓ vpn-bot: active
✓ xray: active
✓ awg-quick@awg0: active
✓ vpnbot-hy2-auth: active   (when Hysteria2 is enabled)
...
```

Overall status is `OK / WARNING / DEGRADED / FAILED`. Secrets, tokens, private keys, and raw
hex values are never shown — only the sanitised status and reason.

**Expected sudo log entries:**

When `PRIVILEGE_HELPERS_ENABLED=true`, every privileged operation (Xray/AWG config apply,
SOCKS5 user create/delete, MTProto secret apply) produces a sudo log entry like:

```
vpn-bot : TTY=... ; PWD=... ; USER=root ; COMMAND=/usr/local/sbin/vpn-bot-xray-apply apply ...
```

These entries are **expected and normal**. They confirm the least-privilege model is working
correctly.

**Signs that require rollback:**

- `FAIL: ... User=root` in checker output — the service is configured to run as root (expected and correct in root+api mode; only a failure in non-root helper mode)
- `FAIL: ... NOPASSWD: ALL` — broad sudo grant is present
- `FAIL: ... writable by vpn-bot` on code/venv/deploy directories
- SQLite `PRAGMA quick_check` returns anything other than `ok`
- Bot starts, issues one key, but Xray/AWG service is immediately DEGRADED with a config apply error
- `sudo -n <helper> status` returns permission errors — sudoers file is incorrect
- Any helper binary not root:root 0755 — must be fixed before the bot can use them

If rollback is needed, see [Rollback after a bad deploy](#rollback-after-a-bad-deploy) below.

## Deploy-gate sudoers audit: cloud-init `NOPASSWD: ALL` artifacts

`scripts/deploy.sh` audits the **whole** `/etc/sudoers.d/` directory during Phase 1
(`check_sudoers_dir`), not just `/etc/sudoers.d/vpn-bot`, before it changes anything:

- a generic shell/interpreter grant in any *active* file is a hard failure;
- a `NOPASSWD: ALL` grant is a hard failure when it can reach one of the project's
  service users — `vpn-bot`, `hysteria`, `mtproxy` or the `User=` of the bot unit — by
  name, through one of their groups (`%vpn-bot`), through `ALL`, or through a
  `User_Alias` (an alias that is not defined in the same file counts as reaching one):

  ```
      vpn-bot: vpn-bot ALL=(ALL) NOPASSWD: ALL
  [deploy][FAIL] /etc/sudoers.d/<file> gives a project service user (vpn-bot hysteria mtproxy) NOPASSWD: ALL (above) — remove that grant
  ```

- the same grant to any other account (an operator's own admin user, cloud-init's
  `ubuntu`) is the operator's decision: a `WARN`, and the deploy goes on:

  ```
  [deploy][WARN] /etc/sudoers.d/<file> contains a NOPASSWD: ALL grant for an account that is not a service user of the project — the operator's decision, not fatal (Z08-021)
  ```

Files whose name contains a `.` or ends in `~` are inert (sudo ignores them) and downgrade to
a `WARN` instead — but one rename makes them live, so they are still flagged. Run the audit
read-only, without mutating anything, with `PHASE1_ONLY=1 sudo scripts/deploy.sh`.
`scripts/vpn-bot-host-check` reports every `NOPASSWD: ALL` line as a `WARN` too.

The steps below remove cloud-init's grant. The deploy no longer stops on it, but a
password-less root for an account that can log in is still worth removing.

### cloud-init writes `90-cloud-init-users`

On cloud-init–provisioned images, `/etc/sudoers.d/90-cloud-init-users` typically contains:

```
ubuntu ALL=(ALL) NOPASSWD:ALL
```

cloud-init **regenerates this file whenever its `users-groups` module runs at boot** — a
re-provision, or a first boot after the instance's cloud-init state is cleared. So even after
you delete it, a re-imaged/re-provisioned host brings it back: that is expected behaviour, not
a regression, and the audit will correctly fail again until the removal is re-applied. On a
static, long-lived VDS that is never re-imaged, the steps below make the removal stick.

### 1. Confirm the grant is inert before removing it

The `ubuntu` grant is only exploitable if someone can actually log in as `ubuntu`. Prove they
cannot:

```bash
# Password login must be locked ("L"). "P"/"NP" means a usable (or empty!) password.
sudo passwd -S ubuntu

# authorized_keys must be empty (0 bytes) or absent — no keys means key login can't succeed.
sudo stat -c '%s %n' /home/ubuntu/.ssh/authorized_keys 2>/dev/null || echo "no authorized_keys"

# sshd must not accept passwords and must not source keys from an unexpected location.
sudo sshd -T | grep -E '^(passwordauthentication|kbdinteractiveauthentication|challengeresponseauthentication|authorizedkeysfile|authorizedkeyscommand)\b'

# Shell (informational): a nologin/false shell is by itself proof no interactive login is possible.
getent passwd ubuntu
```

The grant is **inert** when *either* the account's shell is `nologin`/`false`, **or** all of
these hold together: password locked (`passwd -S` → `L`), `passwordauthentication no` and
keyboard-interactive/challenge-response off, `authorizedkeysfile` pointing only at the
empty/absent `~/.ssh/authorized_keys`, and no `authorizedkeyscommand` serving keys from
elsewhere. If any check fails (usable/empty password, non-empty `authorized_keys`, keys served
from another path, password auth on), treat the grant as **live** and revoke the login path
first (`sudo passwd -l ubuntu`, disable password auth, clear stray keys).

### 2. Remove the grant

The bot runs as root, so the `ubuntu` grant is unnecessary regardless of whether it is inert:

```bash
sudo rm -f /etc/sudoers.d/90-cloud-init-users
sudo visudo -c                          # remaining sudoers set still valid
PHASE1_ONLY=1 sudo scripts/deploy.sh    # audit is green again
```

### 3. Stop cloud-init from recreating it

**Preferred on a static, already-provisioned VDS — disable cloud-init entirely:**

```bash
sudo touch /etc/cloud/cloud-init.disabled
```

With that flag present cloud-init does nothing on subsequent boots, so it never rewrites
`90-cloud-init-users`. Trade-off: cloud-init then stops applying **any** boot-time config
(user/SSH-key seeding, network, mounts, growpart, etc.). For a host provisioned once long ago
and now managed by hand, that is the desired posture — cloud-init has no remaining job to do,
and freezing it removes a whole class of boot-time surprises. Do **not** set this flag on a
host that is re-imaged, autoscaled, or relies on cloud-init for network/SSH seeding.

**If you must keep cloud-init but stop only its user/sudo writes**, add a drop-in instead of
the global kill switch:

```bash
sudo tee /etc/cloud/cloud.cfg.d/99-no-users-sudo.cfg >/dev/null <<'EOF'
# Keep cloud-init active, but stop it managing users and re-writing the
# `ubuntu` NOPASSWD sudoers grant in /etc/sudoers.d/90-cloud-init-users.
users: []
disable_root: true
EOF
```

`users: []` leaves the existing `ubuntu` account untouched but tells cloud-init not to manage
any user, so the `users-groups` module no longer emits the sudoers file. (This also stops
cloud-init seeding SSH keys for cloud users — fine on a hand-managed host.) Re-run
`PHASE1_ONLY=1 sudo scripts/deploy.sh` after either change and, if practical, reboot once to
confirm the file does not come back.

> **Why only the service users are fatal.** A service account (`vpn-bot`, `hysteria`,
> `mtproxy`) runs network-facing code: a `NOPASSWD: ALL` grant there turns any bug in it into
> root. An operator's own admin account with the same grant is a policy choice the deploy
> cannot judge, so it is reported and left to the operator.

## Maintenance mode (bot lockdown)

A superadmin can put the whole bot into maintenance from the admin panel (🛠 *Обслуживание* → 🛠 *Maintenance mode* → enable; ending it asks for a confirmation, since it notifies every user). While it is on, `MaintenanceModeMiddleware` drops every incoming update from non-superadmins and replies with the maintenance banner (a button press gets it as an alert — plain text of at most 200 characters, so the default banner has a short form there and a longer custom banner is cut); only the superadmins in `ADMIN_IDS` keep full access. A typed banner must be one text message, not a command, of at most 3500 characters — anything else is asked again (or use *No text (default)*). The state is persisted in the `maintenance_settings` table, so it **survives a bot restart** — turn it off from the panel when you are done. Use it as a bot-level lockdown for safe DB or backend edits; it is independent of the systemd unit and of backend DEGRADED state (which gates a single backend rather than the whole bot).

## Server status panel

The admin panel's server-status view shows a real-time snapshot (CPU, disk, network, online clients). A superadmin toggle enables the detailed view; the choice is persisted in `server_status_settings.detailed_enabled`. It is a read-only observability panel and never changes backend state.

The view (📊 Мониторинг → server status) refreshes itself every 3 s for as long as it is on screen — no
time limit. Its loop ends when the superadmin leaves it: any other button (of this message or another)
or anything sent to the bot, the message deleted or no longer editable (the bot blocked, …), the role
taken away, the bot stopped or restarted (the loop is a task of the bot process; after a restart the
message simply stops moving). One message has one loop: opening it again replaces the old one.
Telegram's flood control (429) is waited out for the `retry_after` it names, and the loop goes on;
«message is not modified» is not an error.

## Anomaly detection: IP-to-ASN database

The anomaly detector flags a key when it sees too many **distinct networks** in the window (`ANOMALY_UNIQUE_NETS`). To turn a source IP into a network it uses a local copy of the iptoasn IPv4→ASN table at `/opt/vpn-service/data/ip2asn-v4.tsv` (override with `IP2ASN_DB_PATH`). Lookups are an in-memory `bisect`, so the detector never makes a network call. If the file is missing the detector still works — it falls back to `/24` grouping — but ASN grouping is more precise, so keep the file present and fresh.

The table is IPv4-only. An IPv4-mapped IPv6 address (`::ffff:a.b.c.d`, as a dual-stack listener logs it) counts as its IPv4 address; any other IPv6 address collapses to its **`/64`** — the prefix one subscriber line gets, inside which a client picks addresses at will — so a client hopping addresses inside its `/64` is one network, not many (`adapters/ip_asn.py`).

Refresh it with the shipped units (runs unprivileged as `vpn-bot`, writes only `/opt/vpn-service/data`):

```bash
# One-off refresh (safe to run by hand):
sudo -u vpn-bot /opt/vpn-service/deploy/update-ip2asn.sh

# Install + enable the daily timer:
install -m 0644 /opt/vpn-service/deploy/vpn-bot-ip2asn.service /etc/systemd/system/
install -m 0644 /opt/vpn-service/deploy/vpn-bot-ip2asn.timer   /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now vpn-bot-ip2asn.timer
systemctl list-timers vpn-bot-ip2asn.timer   # confirm the next run
```

Installing the timer is the opt-in. From then on every deploy keeps both units and their
environment file `/etc/vpn-bot/env/ip2asn.env` (the `IP2ASN_*` keys and the proxy variables of
`.env`, nothing else) current — `MANAGED_HOST_FILES`, `when=/etc/systemd/system/vpn-bot-ip2asn.timer`.

## WARP routing-rule guard (reassert timer + networkd drop-in)

`warp-routes.service` installs WARP's `ip rule` source rules once at boot. If a
foreign process flushes them later, the tunnel and its table stay healthy while
client traffic silently egresses direct. The 2026-07-24 incident was
**systemd-networkd**, which defaults to `ManageForeignRoutingPolicyRules=yes` and
removes every `ip rule` it did not create on any restart (an unattended `libpam`
upgrade cascaded that restart). Two additive safeguards ship in the repo and **the deploy
installs both** (`MANAGED_HOST_FILES`): the networkd drop-in on every main server, the
reassert units — with the timer enabled — once `warp-routes.service` is on the host. The
deploy does not restart systemd-networkd, so the drop-in takes effect at its next restart.
Full rationale in
[`../docs/warp.md`](warp.md#keep-the-routing-rules-alive-reassert-timer--networkd-drop-in);
to apply the drop-in at once and verify:

```bash
systemctl restart systemd-networkd
systemd-analyze cat-config systemd/networkd.conf | grep -i ManageForeign  # verify
systemctl list-timers warp-routes-reassert.timer   # the reassert timer's next run
```

A restart of `warp-routes.service` is **not** a substitute: its `ExecStop` runs
`vpn-bot-warp-routes del`, briefly dropping live clients' routing. The `reassert`
verb only re-delivers missing rules and never tears anything down.

`update-ip2asn.sh` downloads to a temp file, validates it (≥100k rows, first/last row parse), and only then atomically renames it into place — any failure leaves the existing database untouched. The download is **HTTPS only, redirects included** (`curl --proto '=https' --proto-redir '=https' --tlsv1.2`): a redirect to plain `http`, where the table could be swapped on the way, fails the run. Both the download and the decompressed table are capped at **`IP2ASN_MAX_BYTES`** (an environment variable of the script; a positive number of bytes, default `209715200` = 200 MiB — the real dump is a few tens of MiB): a broken or hostile answer, a gzip bomb included, cannot fill the filesystem the bot's database lives on; over the cap the run fails and the current table stays. The cache picks up the new file automatically (it watches the file's mtime/size), so no bot restart is needed.

## Backup

Back up at least these files before deploys, migrations, and manual backend edits:

```bash
sudo install -m 700 -d /root/vpn-service-backups
sudo tar --xattrs --acls -czf /root/vpn-service-backups/vpn-service-$(date -u +%Y%m%dT%H%M%SZ).tar.gz \
  /opt/vpn-service/.env \
  /opt/vpn-service/data/vpn.db \
  /usr/local/etc/xray/config.json \
  /etc/amnezia/amneziawg/awg0.conf \
  /etc/hysteria/config.yaml \
  /etc/mtproxy
sudo chmod 600 /root/vpn-service-backups/vpn-service-*.tar.gz
```

When Hysteria2 is enabled, keep `/etc/hysteria/config.yaml` in the list — it holds the
irreplaceable TLS/trafficStats secrets (the same file the off-site recovery
bundle preserves); drop the line on deployments without Hysteria2 so `tar` does not warn about
a missing path. Include `/opt/vpn-service/logs` only if operational logs are needed for incident
analysis.
Treat all backups as sensitive because they can contain Telegram tokens, VPN keys, Xray
UUIDs, AWG private/preshared keys, and server endpoints.

## Restore

```bash
sudo systemctl stop vpn-bot
sudo tar --no-overwrite-dir -xzf /root/vpn-service-backups/<backup>.tar.gz -C /
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo awg-quick strip /etc/amnezia/amneziawg/awg0.conf >/dev/null
cd /opt/vpn-service
sudo install -o vpn-bot -g vpn-bot -m 0700 -d /opt/vpn-service/data /opt/vpn-service/logs
sudo chown -R vpn-bot:vpn-bot /opt/vpn-service/data /opt/vpn-service/logs
python deploy/check-nonroot-helper-mode.py
sudo systemctl start vpn-bot
sudo systemctl status vpn-bot
sudo journalctl -u vpn-bot -n 100 --no-pager
```

If `awg-quick` is unavailable but `wg-quick` is the intended tool on the server, run the
equivalent `wg-quick strip` check. Do not run `awg set`, `wg set`, `systemctl restart xray`,
or runtime-changing commands during restore validation until the config files have passed
read-only checks.

### Why every restore carries `--no-overwrite-dir`

`--no-overwrite-dir` above is **load-bearing, not cosmetic**. It tells `tar` to preserve the
metadata of directories that already exist; without it, a root `tar -p -xzf … -C /` applies
the archive's own `./` member to `/` **itself**.

That is the confirmed root cause of the 2026-07-29 outage. The archive a previous deploy had
written was staged in a `mktemp -d` directory (mode `0700` by design), so it carried:

```
drwx------ root/root       0  ./                            <- staging root mode, 0700
drwxr-xr-x root/root       0  ./opt/vpn-service/data/
-rw-r--r-- root/root  602112  ./opt/vpn-service/data/vpn.db
```

Unpacking that into `/` did `chmod 700 /`, and every non-root unit immediately failed with
`status=200/CHDIR`. The same extraction restored `vpn.db` as `root:root 0644` —
world-readable secrets *and* root-owned WAL sidecars on the next open (see the next section).

`scripts/deploy.sh` now defends this in three independent places:

1. archives it builds are harmless at the source — an explicit `0755` staging root, the data
   dir at `0700`, and the `vpn.db` snapshot chowned to `vpn-bot` at `0600` before archiving;
2. the rollback's extraction goes through a single function that carries
   `--no-overwrite-dir`;
3. after any restore a canary re-checks that others can still traverse `/` and every parent
   of the data dir, and that the data dir and `vpn.db*` still have the expected mode/owner.
   A mismatch is reported loudly, naming the path, what it is and what it should be.

**Archives written before that fix still contain the `0700` `./` member — never unpack one
without the flag.** If a restore has already stripped the traverse bit from `/`, every
non-root unit is down and the repair is:

```bash
sudo chmod 0755 /
sudo systemctl start vpn-bot vpnbot-hy2-auth vpn-bot-subscription
```

The `chown -R vpn-bot:vpn-bot /opt/vpn-service/data` line above is **not** cosmetic — see
the next section.

## Shared-WAL DB ownership (`vpn-bot-db-perms`)

`vpn-bot.service` runs as **root**, while `vpnbot-hy2-auth.service` and
`vpn-bot-subscription.service` run as **vpn-bot**. All three open the same
`/opt/vpn-service/data/vpn.db` in `journal_mode=WAL`, and a WAL *reader* must be able to
write the `-wal`/`-shm` sidecars even when it only reads rows.

SQLite's `robustFchown()` gives those sidecars the owner of the **main DB file**, so one
rule is enough: `vpn.db` must be owned by `vpn-bot`. No group-read, setgid or `UMask`
scheme is needed (or wanted — `0600` owned by `vpn-bot` is the tightest thing that works).

The failure mode is `vpn.db` itself becoming root-owned — a root `tar -xzf ... -C /`
restore, a manual `cp`, or a DB created from scratch under root. The sidecars then come out
`root:root` and both readers die with:

```
sqlite3.OperationalError: unable to open database file
```

Guards in place:

- `/usr/local/sbin/vpn-bot-db-perms` runs as `ExecStartPre=` of `vpn-bot.service`, so every
  bot start re-asserts `vpn-bot:vpn-bot` on the data dir (`0700`), `vpn.db`, `vpn.db-wal`
  and `vpn.db-shm` (`0600`) before the bot reopens the DB. It is idempotent and silent when
  nothing needed fixing, is a no-op when not run as root, never creates the DB, and refuses
  to touch anything if the resolved path is empty, `/`, or outside the project data dir.
  Tracked source: `scripts/vpn-bot-db-perms`; `scripts/deploy.sh` installs it (it is a
  `required` out-of-repo helper, so a host that lacks it gets it).
- `scripts/deploy.sh` asserts the resulting ownership after every deploy **and** after the
  rollback branch unpacks a backup; a mismatch is a hard failure through the normal
  rollback path, naming the file, its actual owner and the expected one.
- The data dir belongs to `vpn-bot`, so anything running as `vpn-bot` (the internet-facing
  subscription endpoint among them) can swap `vpn.db`, a sidecar or the dir itself for a
  symlink (`vpn.db-wal -> /etc/sudoers.d/x`). A root `chown`/`chmod` follows such a link
  and would hand its target to `vpn-bot`. So neither the helper nor `scripts/deploy.sh`
  ever does that: the deploy's `fix_db_perms` (the rollback's ownership repair) runs this
  same helper, which checks **every** target first and **refuses with exit 2, changing
  nothing**, when any of them is a symlink; it changes owners with `chown -h` (a link
  swapped in after the check is itself re-owned, never its target) and modes **as the
  owner** through `setpriv` (util-linux, present on every supported Ubuntu/Debian; a host
  without it fails the step instead of chmod'ing as root). On a refusal the deploy's
  rollback stops at the ownership step with `vpn-bot-db-perms refused or failed` and the
  link's target is untouched: remove the link (`sudo find /opt/vpn-service/data -type l
  -ls`, then `sudo rm` it — the real file is restored by the next deploy or from a
  backup), then rerun the deploy.

After any manual restore or `cp` of the DB, run it by hand and restart the readers:

```bash
sudo /usr/local/sbin/vpn-bot-db-perms
sudo systemctl restart vpn-bot vpnbot-hy2-auth vpn-bot-subscription
sudo ls -l /opt/vpn-service/data/    # expect vpn-bot:vpn-bot on vpn.db and the sidecars
```

A host that deliberately keeps `vpn.db` outside `/opt/vpn-service/data` must declare that
directory as `DB_PERMS_DATA_ROOT=<dir>` in `/opt/vpn-service/.env` (the same file the unit
loads via `EnvironmentFile=`); otherwise the helper's path guard refuses to run.

## Off-site backup coverage and recovery bundle

> **To restore or move a server, use the full snapshot** (`vpnbot_full_*.tar.gz.enc`,
> `OFFSITE_BACKUP_INCLUDE_FULL`): one versioned, verified artifact that «🧙 Мастер → 💾 Бэкап и
> восстановление → ♻️ Восстановить из бэкапа» lays over a fresh install — no CLI but install.sh
> ([backup-restore.md](backup-restore.md)). The three artifacts below are for reading by hand.

The scheduled off-site backup (`OFFSITE_BACKUP_ENCRYPTION_KEY`) delivers three encrypted
documents to admins via Telegram:

- `vpnbot_backup_*.db.enc` — full SQLite snapshot (users, keys, proxy accesses, traffic stats, settings). Per-client data is re-applied into the live configs on startup.
- `vpnbot_recovery_*.tar.gz.enc` — the **recovery bundle** (when `OFFSITE_BACKUP_INCLUDE_CONFIGS=true`): `.env`, Xray `config.json` (REALITY private key + shortIds), AWG `.conf` (interface private key), managed MTProto secrets, the WARP config, and (when Hysteria2 is enabled) the hysteria-server `config.yaml`. These are the irreplaceable server-side secrets that are **not** in the DB — without them a rebuilt server issues new keypairs and breaks every already-issued client. Unreadable/missing files are skipped and recorded in the bundle's `MANIFEST.json`.
- `vpnbot_system_*.tar.gz.enc` — the **system bundle** (when `OFFSITE_BACKUP_INCLUDE_SYSTEM=true`): host-level state that neither artifact above ever carried. The path list is `OFFSITE_BACKUP_SYSTEM_PATHS` (default: `DEFAULT_OFFSITE_SYSTEM_PATHS` in `config/settings.py`), plus `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` for host-specific paths. Directories are walked recursively; what the walk leaves out is [below](#what-the-system-bundle-leaves-out).

All three are encrypted with the **same** `OFFSITE_BACKUP_ENCRYPTION_KEY` and share the same
30-day decrypt TTL (`BACKUP_MAX_AGE_DAYS`). Delivery is independent: one artifact failing does
not suppress the others, and only the DB snapshot moves the scheduling anchor
(`schema_meta.last_offsite_backup`).

### What the system bundle covers

| What | Why a rebuild fails without it |
|---|---|
| `/root/.acme.sh` | `account.conf` holds the DNS-API token. Without it the certificate can **never** be reissued: in 90 days TLS dies for Hysteria2 and for the nginx decoy REALITY points at. |
| `/etc/vpn-bot`, `/etc/hysteria` | Live cert/key, `warp-split.list` and its kill flag, the `masq/` mirror of the decoy. |
| `/etc/nginx/conf.d`, `nginx.conf` | The repo ships no nginx template at all — both loopback blocks exist only on the host. |
| `/etc/danted.conf` | `external:` is what puts SOCKS5 inside the tunnel; the `deploy/` templates are examples, not the live file. |
| `/etc/sysctl.d`, `/etc/sysctl.conf` | `rp_filter=2`, without which source-based routing into the WARP table does not work. Plus forwarding, BBR, buffers. |
| `/etc/ufw/*`, `/etc/fail2ban/jail.local` | User rules and the forwarded-traffic policy. |
| `/etc/ssh` | `sshd_config`, `sshd_config.d/`, public host keys. **Private host keys are excluded on purpose** and flagged in the manifest as `excluded_by_policy`. |
| `/etc/systemd` | Units **and the enablement symlinks** in `*.wants` — some units exist in no other copy — plus `journald.conf`, `network/` and every `*.conf.d` drop-in directory (`journald.conf.d/`, `networkd.conf.d/`: managed host state, see [host-state.md](host-state.md)). The whole directory, so a drop-in directory added later is covered without a code change. |
| `/var/spool/cron/crontabs`, `/etc/cron.d` | Every user's crontab and the system cron jobs. On the reference host only root's crontab has a line: the acme.sh `--cron` renewal. |
| `/etc/logrotate.d` | Log-rotation rules, including the repo-managed `xray` rule (`copytruncate`). |
| `/etc/sudoers.d` | The sudo rules non-root helper mode runs on. No secrets: this is the rule set, not `/etc/shadow`. |
| `/var/www` | The REALITY decoy site (`DECOY_ROOT`, normally `/var/www/<site>`). selfsteal serves these exact bytes, so a rebuilt decoy must match byte for byte. It is in the built-in list rather than left to `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS`, where one forgotten variable is a silent gap; `_EXTRA_PATHS` remains for a decoy kept outside `/var/www`. |
| `/etc/passwd`, `/etc/group` | Firewall rules match traffic by **numeric** uid (`--uid-owner`). A host with different UIDs silently routes traffic to the wrong place. `/etc/shadow` is not included. |
| `/etc/amnezia`, `/usr/local/sbin`, `/etc/apt/sources.list.d` | `out-warp-routes.list`, live copies of the helper scripts (some have drifted from the templates) and the PPA the DKMS module is built from. |

Deliberately **not** covered: binaries (`/usr/local/bin/{xray,hysteria,wgcf}` — reinstallable),
the amneziawg DKMS build, private SSH host keys, and host identity (MAC/IP in `/etc/netplan` are
bundled for reference, not for restoring onto different hardware).

### What the system bundle leaves out

Inside the walked paths, some entries are excluded by policy:

| Excluded | Why | Configurable |
|---|---|---|
| `ssh_host_*_key` (matched on the file name) | SSH host private keys: one decrypted bundle would let anyone impersonate the host, and a rebuilt host generates fresh keys anyway. | **no** — a hard policy that `OFFSITE_BACKUP_SYSTEM_EXCLUDE` cannot switch off |
| `*.bak`, `*.bak.*`, `*.bak-*`, `*.bak[0-9]*` | Config copies: the bot's own `config.json.<stamp>.<ns>.<token>.bak` (the newest `XRAY_CONFIG_BACKUP_KEEP`, 10 by default; `awg0.conf.*.bak` up to `CONFIG_BACKUP_KEEP_LAST`, 20), `install-config.sh`'s `config.yaml.bak.<stamp>` (the newest `HYSTERIA_CONFIG_BACKUP_KEEP`, 3 by default), the root helpers' `<name>.<ns>.bak` of `config.json`, `awg0.conf`, `managed-secrets.json` and `mtproxy.env` (helper mode; the newest 10 of each, a fixed number — [deploy/helpers/README.md](../deploy/helpers/README.md#backup-retention)), hand-made `cert.pem.selfsigned.bak`, `config.yaml.bak443`, `config.json.bak-<date>`. The live config is already in this bundle or in the recovery bundle — and in `/etc/amnezia` every copy is one more copy of the AWG private keys. | yes |
| `/root/.acme.sh/dnsapi/*`, `deploy/*`, `notify/*` | About 276 of acme.sh's own hook scripts; installing acme.sh brings them back. `account.conf` (the DNS-API token) and the issued certificates stay in. | yes |

The configurable list is `DEFAULT_OFFSITE_SYSTEM_EXCLUDE` in `config/settings.py`.
`OFFSITE_BACKUP_SYSTEM_EXCLUDE` replaces it (empty = the built-in list; a glob that matches
nothing, such as `/nonexistent/*`, switches it off) and `OFFSITE_BACKUP_SYSTEM_EXCLUDE_EXTRA`
adds to it — see [configuration.md](configuration.md#off-site-encrypted-backup).

- Each glob is matched with `fnmatch` against the entry's **full path**, and `*` also matches
  `/`: `*.bak-*` also catches every file under a directory named `nginx.bak-2026/`. A glob must
  be absolute or start with `*`, otherwise the bot refuses to start.
- A symlink is matched by the path of the link itself, not by its target.
- An excluded entry is still listed in `MANIFEST.json` — `included: false`,
  `reason: "excluded_by_policy"`, no content — and does not count towards the size limits.

> `ProtectHome=` in the unit must be `read-only`, not `true`. With `true` systemd masks `/root`
> with an empty tmpfs, and `/root/.acme.sh` plus `/root/.ssh/authorized_keys` land in
> `MANIFEST.json` as skipped — while the bundle still looks healthy. See `deploy/vpn-bot.service`.

To restore from the bundle on a clean server:

```bash
# Decrypt (KEY = OFFSITE_BACKUP_ENCRYPTION_KEY, stored OUTSIDE the bundle):
python -c "from cryptography.fernet import Fernet; open('recovery.tar.gz','wb').write(Fernet(b'KEY').decrypt(open('vpnbot_recovery_*.tar.gz.enc','rb').read()))"
tar xzf recovery.tar.gz            # MANIFEST.json lists each file's original absolute path
# Same key, same procedure for vpnbot_system_*.tar.gz.enc.
# Place each file back at its MANIFEST path, restore the .db.enc snapshot, validate
# configs (see Restore above), then start vpn-bot so startup reconciliation runs.
```

**Check `summary` in `MANIFEST.json` after every backup.** An unreadable source is merely
skipped and logged as a warning — delivery still reports success, and a bundle with degraded
coverage looks exactly like a complete one. The system bundle's `summary` block
(`files_included` / `files_skipped` / `symlinks` / `skipped_by_reason` / `bytes_included` /
`truncated`) exists to make that a one-glance check. `skipped_by_reason` counts every entry left
out by its reason, e.g. `{"FileNotFoundError": 2, "excluded_by_policy": 318}`: the
`excluded_by_policy` count is what the policy above cut on purpose, and anything else in it is
coverage lost. `symlinks` counts the links recorded. `truncated: true` means a size limit fired
and some files were left out.

Because the bundle contains `.env` (which itself holds `OFFSITE_BACKUP_ENCRYPTION_KEY`), keep
the key in a separate secret store — otherwise the bundle cannot be decrypted. For the same
reason the system bundle is a first-class secret: it carries TLS private keys and the DNS-API
token.

## Firewall and exposed ports

The main server's UFW is computed, not typed: `scripts/vpn-bot-ufw-apply` opens the public port of
every protocol that `.env` enables and that is not removed from the host — Xray `443/tcp`, the AWG
`ListenPort/udp` and the route rule of its clients, Hysteria2 `HYSTERIA2_PORT/udp`, SOCKS5, the
subscription endpoint, MTProto — plus `SSH_PORT` and `deploy/host/ufw/extra.list`, and closes what
is no longer in that set ([host-state.md](host-state.md#the-firewall-ufw)). The deploy runs it, so
does the bot when a protocol is switched on or removed. Never `ufw allow` by hand: put a rule that
is neither a module's nor ssh's into `extra.list`.

- Keep the `hy2_auth` endpoint (`HYSTERIA2_AUTH_LISTEN`) and the Hysteria2 Traffic Stats API
  (`HYSTERIA2_STATS_LISTEN`) bound to loopback only, and `XRAY_STATS_SERVER` bound to localhost,
  for example `127.0.0.1:<port>`. Never expose the Xray stats API to the internet. The deploy's
  listener check fails on a public TCP listener the set neither allows nor declares
  closed (`main|closed <port>/tcp|<why>` in `extra.list`).
- The routed policy is never changed: AWG clients reach the internet through their route rule.

Example read-only checks:

```bash
sudo ufw status verbose
sudo ss -tulnp
```

## Read-only health checks

```bash
sudo systemctl status vpn-bot --no-pager
sudo systemctl status xray --no-pager
sudo systemctl status danted --no-pager
sudo ss -tlnp | grep 31337
sudo systemctl status mtproxy --no-pager
sudo ss -tlnp | grep 8443
sudo systemctl status hysteria-server vpnbot-hy2-auth --no-pager   # if Hysteria2 is enabled
sudo ss -ulnp | grep :443                                           # public Hysteria2 UDP port
curl -s http://127.0.0.1:8444/healthz                               # hy2_auth liveness (loopback)
sudo systemctl status vpn-bot-subscription --no-pager               # if the subscription endpoint is deployed
sudo ss -tlnp | grep -E '8445|2096'                                 # its loopback + public HTTPS ports
curl -si http://127.0.0.1:8445/sub/not-a-real-token | head -1        # expect 404 (see docs/subscription.md)
sudo journalctl -u vpn-bot -n 100 --no-pager
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo awg show
sudo awg-quick strip /etc/amnezia/amneziawg/awg0.conf >/dev/null
sqlite3 /opt/vpn-service/data/vpn.db "PRAGMA quick_check; SELECT status, key_type, COUNT(*) FROM vpn_keys GROUP BY status, key_type;"
```

If `XRAY_STATS_SERVER` is configured locally, query it only from the server or localhost.
Confirm that bot DB status, Xray config clients, AWG config peers, and AWG runtime peers agree
after create/revoke/delete operations.

## Degraded recovery

The bot marks a backend DEGRADED when reconciliation or post-apply compensation cannot prove
that SQLite and the server runtime are safe to mutate automatically. DEGRADED is
backend-specific — other backends keep working unless they are also DEGRADED.

### Xray degraded recovery

Xray DEGRADED blocks only Xray create/revoke/delete/manual reconcile. AWG, SOCKS5, and MTProto
continue unless separately degraded.

```bash
sudo systemctl status xray --no-pager
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo jq '[.inbounds[]?.settings.clients[]? | {email}]' /usr/local/etc/xray/config.json
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, key_type, COUNT(*) FROM vpn_keys WHERE key_type='xray' GROUP BY status, key_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Check for manual clients/orphans, failed pending statuses, and config syntax errors. Restore
from backup or remove only confirmed bot-managed drift, then restart `vpn-bot` and re-open
admin backend diagnostics.

### AWG degraded recovery

AWG DEGRADED blocks only AWG create/revoke/delete/manual reconcile. Xray, SOCKS5, and MTProto
continue unless separately degraded.

```bash
sudo systemctl status awg-quick@awg0 --no-pager
sudo awg show
sudo awk '/^# vpn-bot key_id=|^PublicKey =|^AllowedIPs =/{print}' /etc/amnezia/amneziawg/awg0.conf
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, key_type, COUNT(*) FROM vpn_keys WHERE key_type='awg' GROUP BY status, key_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Do not print AWG private keys or preshared keys into tickets/chat. Compare public keys/client
IPs only, fix confirmed drift from backup or manual state, then restart `vpn-bot`.

### SOCKS5 degraded recovery

SOCKS5 DEGRADED blocks only SOCKS5 issue/revoke/delete. Xray, AWG, and MTProto continue unless
separately degraded.

```bash
sudo systemctl status danted --no-pager
getent passwd | awk -F: '$1 ~ /^vpn_socks_/ {print $1}'
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, access_type, COUNT(*) FROM proxy_accesses WHERE access_type='socks5' GROUP BY status, access_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Check that every managed Linux user starts with `SOCKS5_LOGIN_PREFIX`; do not print SOCKS5
passwords. Lock/delete only confirmed bot-managed stray users, restore SQLite from backup if
needed, then restart `vpn-bot`.

### MTProto degraded recovery

MTProto DEGRADED blocks only MTProto issue/revoke/delete. Xray, AWG, and SOCKS5 continue unless
separately degraded.

```bash
sudo systemctl status mtproxy --no-pager
sudo jq '{secret_count: (.secrets | length), fingerprints: [.secrets[]?.fingerprint]}' /etc/mtproxy/vpn-bot/managed-secrets.json
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, access_type, COUNT(*) FROM proxy_accesses WHERE access_type='mtproto' GROUP BY status, access_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Do not print raw MTProto secrets. In static mode, per-user server-side revoke is impossible;
rotate `MTPROTO_SECRET` if a copied shared secret must be invalidated. In managed mode, compare
counts/fingerprints, restore managed files from `/etc/mtproxy/vpn-bot/backups` if needed, restart
`mtproxy`, then restart `vpn-bot`.

### Hysteria2 backend health & recovery

Unlike Xray/AWG/SOCKS5/MTProto, a Hysteria2 `DEGRADED` mark is **informational only and never
blocks** issuing or revoking keys — Hysteria2 issuance/revocation are pure `vpn.db` writes with no
apply step, so there is nothing to gate. The `Hysteria2: OK/DEGRADED` entry reflects **data-plane
liveness** only: a background loop polls the `hy2_auth` `GET /healthz` endpoint every
`HYSTERIA2_HEALTH_INTERVAL` seconds. `DEGRADED` therefore means "the handshake-auth data plane is
unreachable", i.e. new handshakes are being rejected even though the bot's key rows are intact.

```bash
sudo systemctl status vpnbot-hy2-auth --no-pager        # the loopback handshake-auth endpoint
sudo systemctl status hysteria-server --no-pager         # the Hysteria2 data plane itself
curl -s http://127.0.0.1:8444/healthz                    # 200 {"ok":true} when vpn.db is readable
sudo journalctl -u vpnbot-hy2-auth -n 100 --no-pager    # DB faults are logged at ERROR here
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, COUNT(*) FROM vpn_keys WHERE key_type='hysteria2' GROUP BY status;"
```

Recovery is service-level, not config reconciliation: bring `vpnbot-hy2-auth` (and, if needed,
`hysteria-server`) back to active — the endpoint reads the **live** database, so once it is
healthy again revokes/issues already reflect on the next handshake with no data-plane restart. If
`GET /healthz` returns `503`, the endpoint cannot read `vpn.db` (locked/corrupt or a missing WAL
`ReadWritePaths` grant — see [Deployment → Hysteria2 data plane](deployment.md#hysteria2-data-plane-hy2_auth-endpoint));
fix the database access first. Per-key traffic, the online count and revoke-`/kick` additionally
require the Traffic Stats API (`HYSTERIA2_STATS_SECRET`); when it is unset those stay blank but do
not affect handshake auth or the health entry.

## Rollback after a bad deploy

> ⚠️ **Back up first.** Always create a backup before rolling back code (see [Backup](#backup)).
> A code rollback does not roll back runtime state — SQLite, Xray config, and AWG config need
> separate restoration if the deploy already modified them.

> **Automated deploys (`scripts/redeploy.sh` → `scripts/deploy.sh`).** The deploy script rolls
> back automatically on a failed assertion, restoring code, venv, DB, configs, and the unit.
> Two things to know: it restores the DB snapshot taken *before* the new code started, so
> writes made while the new bot was live during the post-start health-check window are
> discarded; and it only performs a same-privilege-model deploy (a model switch is gated behind
> `ALLOW_MODEL_SWITCH=1` and a prior host migration — see the Deploy section in the
> [README](../README.md)). The manual steps below are for a hand-rollback when you are not
> using the script.
>
> **Sidecars are rolled back too.** A rollback restores the tree to `PREV_SHA` (on local
> `main`), the venv and the DB, starts `vpn-bot`, then restarts every [sidecar
> unit](#the-deploy-restarts-the-sidecar-units-too) the deploy had restarted, so none keeps
> running the new code. One that does not come back is named in the `ROLLBACK REPORT` with the
> command to restart it by hand.

> **The health poll.** After `systemctl start` the bot must become `active` within
> `HEALTH_TIMEOUT` (60 s), then **stay** `active` with no restart for `HEALTH_SETTLE` (15 s,
> polled every 2 s — longer than the unit's `RestartSec=5`), then reach the deployed schema
> within `SCHEMA_WAIT_TIMEOUT` (60 s) without crash-looping. The stay-up window is what
> catches a build that dies right at start: under `Type=simple` `is-active` is true at fork,
> before `main.py` has imported anything, and a deploy with no migration has no schema wait to
> see the crash in. Any of the three failing is a rollback, with the unit's last journal lines
> in the deploy log.

> ⏱️ **Rollback loses the health-poll data window — deploy mutating changes at low traffic.**
> Rollback restores the DB from the backup snapshot taken *before* the mutation. But the new
> bot is started and then health-polled for up to `HEALTH_TIMEOUT` (**~60 s** by default)
> before the deploy is verified. Any rows the new bot writes *inside that window* — a key
> issued, a payment recorded, a config handed out in that minute — are **not** in the
> pre-mutation snapshot, so a rollback **discards them**: the key issued in that minute simply
> vanishes. The window is short but not zero. The rule that follows: **run any mutating deploy
> in a low-traffic window**, so that if it does roll back, no freshly issued key or record is
> lost. (`scripts/redeploy.sh` with `CHECK=1` / `PHASE1_ONLY=1` is read-only and has no such
> window — only the real Phase 2 deploy does.)

**Step 1 — stop the service and back up runtime state:**

```bash
sudo systemctl stop vpn-bot
sudo tar --xattrs --acls -czf /root/vpn-service-backups/pre-rollback-$(date -u +%Y%m%dT%H%M%SZ).tar.gz \
  /opt/vpn-service/.env \
  /opt/vpn-service/data/vpn.db \
  /usr/local/etc/xray/config.json \
  /etc/amnezia/amneziawg/awg0.conf
sudo chmod 600 /root/vpn-service-backups/pre-rollback-*.tar.gz
```

**Step 2 — roll back the code:**

```bash
cd /opt/vpn-service
git log --oneline -5
git checkout -f -B main <previous_commit>
.venv/bin/pip install --require-hashes -r constraints-hashed.txt
```

`git checkout -f -B main` discards all local code changes on the server, like
`git reset --hard`, and keeps the tree on local `main` as the deploy does. Only use it when
rolling back an unwanted deploy.

> **`init_db.py` is for fresh installs only.** Do NOT run `init_db.py` during rollback — it
> requires `BOT_TOKEN`/`ADMIN_IDS` and will attempt forward migrations on the existing
> database. The bot bootstraps the schema on startup; if the previous version is
> schema-compatible, simply restarting the service is sufficient.

**Step 3 — restore runtime state from backup if the failed deploy modified it:**

```bash
# Restore SQLite DB if the failed deploy changed DB schema or data
sudo cp /root/vpn-service-backups/<backup>.tar.gz /tmp/
sudo tar --no-overwrite-dir -xzf /tmp/<backup>.tar.gz -C / opt/vpn-service/data/vpn.db

# Restore Xray config if changed
sudo tar --no-overwrite-dir -xzf /tmp/<backup>.tar.gz -C / usr/local/etc/xray/config.json
sudo xray run -test -config /usr/local/etc/xray/config.json

# Restore AWG config if changed
sudo tar --no-overwrite-dir -xzf /tmp/<backup>.tar.gz -C / etc/amnezia/amneziawg/awg0.conf
```

**Step 4 — restart and verify:**

```bash
sudo systemctl start vpn-bot
sudo systemctl status vpn-bot
sudo journalctl -u vpn-bot -n 100 --no-pager
```

## Maintenance — update from GitHub

```bash
cd /opt/vpn-service
sudo git pull --ff-only
sudo /opt/vpn-service/.venv/bin/pip install --require-hashes -r constraints-hashed.txt
python deploy/check-nonroot-helper-mode.py
sudo systemctl restart vpn-bot
# The sidecars run the same tree from their own units and hold the code in memory.
# `scripts/redeploy.sh` restarts them for you; this hand path does not, so do it here —
# skip it and the endpoints keep serving the code you just replaced.
sudo systemctl restart vpn-bot-subscription vpnbot-hy2-auth   # only the ones this host runs
python deploy/check-nonroot-helper-mode.py
```

**Prefer `scripts/redeploy.sh` to this hand path.** It gates, backs up, rolls back on a failed
assertion, and restarts every [sidecar unit](#the-deploy-restarts-the-sidecar-units-too) that
was active — the hand path above does none of that.

**Managed MTProto: the wrapper on the hand path.** The pull above updates the tracked
source `deploy/run-mtproxy-managed`, but the wrapper that systemd actually runs is the
installed runtime copy at `/opt/vpn-service/scripts/run-mtproxy-managed`
(`MTPROTO_MANAGED_WRAPPER_PATH`), a gitignored install artifact `git pull`/`git reset` leave
alone. `scripts/deploy.sh` refreshes it (an `OUT_OF_REPO_HELPERS` entry: installed atomically,
`mtproxy` restarted when it was running, the old copy restored on a rollback) — so with
`scripts/redeploy.sh` there is nothing to do. Only on this hand path re-install it yourself,
or the proxy keeps running a stale wrapper:

```bash
# Refresh the managed-MTProto wrapper from its updated tracked source (root:root 0700).
sudo install -m 700 -o root -g root \
  deploy/run-mtproxy-managed /opt/vpn-service/scripts/run-mtproxy-managed
sudo systemctl restart mtproxy
sudo systemctl status mtproxy --no-pager
# Confirm the runtime copy now matches the source, and the tree stays clean:
sudo cmp deploy/run-mtproxy-managed /opt/vpn-service/scripts/run-mtproxy-managed \
  && echo "wrapper up to date"
git status --porcelain   # scripts/run-mtproxy-managed is gitignored -> not listed
```

Do not run production DB migrations as root against `/opt/vpn-service/data/vpn.db`. The
service bootstraps schema/migrations on startup as `vpn-bot`; if you must run `init_db.py`
manually, run it with the same non-root identity and environment as the service.

## Manual VDS verification after fixes

On a staging user before production use:

1. Create one Xray key, verify it is active in DB and present in Xray config.
2. Revoke and delete the Xray key, verify DB/config/runtime no longer allow access.
3. Create one AWG key, verify DB, `awg0.conf`, and `awg show` agree.
4. Revoke and delete the AWG key, verify peer removal from config and runtime.
5. (Hysteria2, when `HYSTERIA2_ENABLED`) Create one Hysteria2 key, verify it is active in DB (`key_type='hysteria2'`) and that a fresh client handshake authenticates — the accepted handshake is logged in `journalctl -u vpnbot-hy2-auth`.
6. Revoke the Hysteria2 key and confirm the next handshake is rejected with **no data-plane restart** (the `hy2_auth` endpoint reads the live DB). With the Traffic Stats API enabled (`HYSTERIA2_STATS_SECRET`), confirm the already-live session is also torn down by the best-effort `/kick`.
7. Open "Прокси" as an approved test user, issue SOCKS5 after confirmation, and verify the message contains Host, Port, Login, Password, and URL.
8. Issue MTProto after confirmation and verify the plain Telegram link appears before the `dd` link.
9. In `MTPROTO_MODE=managed`, issue MTProto for test user A and record only the non-secret fingerprint/count from admin status.
10. Issue MTProto for test user B and confirm admin status shows two active managed MTProto accesses.
11. Hard-block or admin-revoke test user A, then confirm the managed secrets file no longer contains A's fingerprint while B's fingerprint remains active.
12. Confirm user B's Telegram MTProto link still works after user A is revoked.
13. Simulate a failed apply on staging, for example by temporarily pointing `MTPROTO_SERVICE_NAME` to a failing test unit or stopping the listener check path, then revoke/issue and confirm rollback restores the previous managed secrets/env files and `mtproxy` returns to active/listening.
14. In `MTPROTO_MODE=static`, block the user and confirm MTProto is deactivated only in SQLite.
15. Check that bot logs and audit output do not contain SOCKS5 passwords, `MTPROTO_SECRET`, or managed raw MTProto secrets.
16. Check `systemctl cat mtproxy`, `systemctl show mtproxy -p User -p Group -p ExecStart -p Environment`, and `journalctl -u mtproxy -n 100 --no-pager` for absence of raw MTProto secrets.
17. Check managed file permissions:
    ```bash
    sudo stat -c '%U:%G %a %n' /opt/vpn-service/scripts/run-mtproxy-managed /etc/mtproxy/vpn-bot/managed-secrets.json /etc/mtproxy/vpn-bot/mtproxy.env
    sudo find /etc/mtproxy/vpn-bot/backups -maxdepth 2 -printf '%u:%g %m %p\n'
    ```
18. Send an announcement with approved, pending, and blocked test users; only approved users and superadmins should receive it.
