# Deployment

The supplied systemd unit expects the project in `/opt/vpn-service`. If you deploy
elsewhere, update `deploy/vpn-bot.service` before installing it.

There are two deployment models:

- **Root deployment (current default — `XRAY_APPLY_MODE=api`, `User=root`).** Keys change in
  the running Xray through its gRPC API, and [nobody else's connection breaks](#open-connections-when-a-key-changes);
  no sudo helpers needed. This is what the shipped `deploy/vpn-bot.service` is configured for.
- **Non-root deployment (privilege-helper mode, `User=vpn-bot`).** Hardened: every
  privileged backend change goes through fixed sudo helpers. Opt in by editing the unit
  and setting `PRIVILEGE_HELPERS_ENABLED=true`.

> ⚠️ **`deploy/vpn-bot.service` is the authoritative source.**
> Every deploy copies it verbatim to `/etc/systemd/system/vpn-bot.service`. Manual edits to
> the system service file are overwritten on the next deploy. The current repo file runs the
> bot as `User=root` with `ProtectSystem=false` for `XRAY_APPLY_MODE=api`. If you switch
> deployment models, update `deploy/vpn-bot.service` first — do not edit the system file
> directly.

## Xray API Mode

> ⚠️ **`XRAY_APPLY_MODE=api` requires root and is incompatible with privilege helpers.**
> This is the **single canonical statement** of the api/root rule; the rest of the docs link
> here.
> - `XRAY_APPLY_MODE=api` is the **only** mode that adds/removes Xray keys without restarting
>   the Xray service. Without it, every key creation or deletion causes a full Xray restart,
>   which drops all active connections.
> - `XRAY_APPLY_MODE=api` is **incompatible** with `PRIVILEGE_HELPERS_ENABLED=true` — the bot
>   refuses to start if both are set simultaneously.
> - To use api mode, the bot **must run as root** (`User=root` in the service file) with
>   `PRIVILEGE_HELPERS_ENABLED=false`.
> - In the non-root privilege-helper model use `XRAY_APPLY_MODE=restart` (or `reload`); the
>   helper ignores `api`/`reload` and always restarts Xray.

For a hardened production deployment, prefer the non-root privilege-helper model: it keeps
the bot unprivileged at the cost of a brief Xray restart on each key change.

### Open connections when a key changes

In api mode a key that is issued or revoked changes the users of the running inbound
(`xray api adu` and `rmu`), the inbound itself stays. **Nobody else's connection breaks**
(checked with Xray 25.10.15 to 26.12.22). A revoked key opens no new connection from that
moment on; one it has open lives until the app closes it, and on Xray 26.12.22 it ends at once.

The inbound is still rebuilt (`xray api rmi` + `adi`) in two cases:

- **The key has a shortId of its own** (`XRAY_MANAGE_SHORT_IDS=true`, off by default). The API
  cannot change the list of shortIds in a running inbound. A key issued while it was on keeps
  its shortId, so its revoke is a rebuild too.
- **Xray did not confirm the change**, for example because `config.json` was edited by hand and
  Xray was not restarted, or the client has no label (`email`) there. The log says
  `rebuilding the inbound` and why.

Up to Xray 26.11.9 open connections outlive a rebuild. **On Xray 26.12.22 it ends the open
connections of everybody on the inbound**, those of the XHTTP keys too: they come in through
`vless-in`. The apps reconnect by themselves, but a call or a download breaks. So on this
version leave `XRAY_MANAGE_SHORT_IDS=false` unless you need it.

One change restarts Xray as a whole and breaks everybody's connections on any version: the first
key issued or revoked after `WARP_PROXY_EGRESS_ENABLED` or the address of the WARP tunnel changed
([warp.md](warp.md)).

### Required `.env` variables for api mode

```dotenv
XRAY_APPLY_MODE=api
XRAY_INBOUND_TAG=vless-in          # must match the "tag" field on the VLESS inbound in config.json
XRAY_STATS_SERVER=127.0.0.1:10085  # must match the dokodemo-door api inbound port
```

Also set `PRIVILEGE_HELPERS_ENABLED=false` (or omit it) when using api mode.

### One-time server preparation

Before starting the bot in api mode, configure the Xray API inbound and tag the VLESS
inbound in `/usr/local/etc/xray/config.json`:

> On a **fresh host**, start from `deploy/xray/config.skeleton.json` — the tracked shape
> of this file, with everything below already in place and every secret left as a
> placeholder. It is not installed by a deploy (the bot rewrites `config.json` at
> runtime, so nothing may copy over it); see
> [backend-config-sync.md](backend-config-sync.md#bootstrap-on-a-fresh-or-migrated-host)
> for the bootstrap steps, and for the read-only drift check that Phase 1 runs against
> that skeleton on every deploy.

1. Add `"tag": "vless-in"` to your VLESS inbound object (use whatever tag you set as
   `XRAY_INBOUND_TAG`):

```json
{
  "inbounds": [
    {
      "tag": "vless-in",
      "port": 443,
      "protocol": "vless",
      "...": "..."
    }
  ]
}
```

2. Ensure the Xray API block and a `dokodemo-door` API inbound are present in
   `config.json`. The port must match `XRAY_STATS_SERVER`:

```json
{
  "api": {
    "tag": "api",
    "services": ["HandlerService", "StatsService", "LoggerService"]
  },
  "inbounds": [
    {
      "tag": "api-in",
      "listen": "127.0.0.1",
      "port": 10085,
      "protocol": "dokodemo-door",
      "settings": { "address": "127.0.0.1" }
    }
  ],
  "routing": {
    "rules": [
      { "inboundTag": ["api-in"], "outboundTag": "api", "type": "field" }
    ]
  }
}
```

3. Restart Xray once so the tag takes effect and verify the config:

```bash
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo systemctl restart xray
sudo systemctl status xray --no-pager
```

> **Prerequisite you did not install and this repo does not track: the single-config drop-in.**
> Everything above — and the bot's whole Xray apply path — assumes the running daemon loads *one
> file*, `XRAY_CONFIG_PATH` (default `/usr/local/etc/xray/config.json`). That is **not** upstream
> Xray's default: the stock unit runs `xray run -confdir …`, which merges a directory. What pins it
> to the single file is a systemd drop-in the upstream `install-release.sh` writes:
>
> ```bash
> # read-only check — expect: ExecStart= (empty, to reset) then `xray run -config <path>`
> systemctl cat xray | sed -n '/donot_touch/,$p'
> ls -l /etc/systemd/system/xray.service.d/
> ```
>
> If that drop-in is missing or was replaced by a `-confdir` variant, the bot will keep rewriting
> `config.json` correctly and the daemon will keep ignoring it — revokes appear to succeed and
> change nothing. The file is **deliberately not tracked here**: it is owned by the upstream
> installer, which stamps it `10-donot_touch_single_conf.conf` and warns in the file itself that
> anything you change in it is lost on the next Xray update. Verify it, don't vendor it.

4. Install the service file and start the bot:

```bash
sudo cp deploy/vpn-bot.service /etc/systemd/system/vpn-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now vpn-bot
sudo systemctl status vpn-bot
```

`deploy/vpn-bot.service` already contains `User=root`, `ProtectSystem=false`, and no
`ReadWritePaths` restrictions — no manual edits to the service file are needed.

## Root deployment model (api mode, `User=root`)

The repo service file is already configured for root+api mode. See [Xray API Mode](#xray-api-mode)
above for required `.env` variables and one-time Xray config preparation. There is no need to
create a `vpn-bot` system user or install sudo helpers for this model.

## Non-root deployment model (privilege-helper mode, `User=vpn-bot`)

Install `deploy/vpn-bot.nonroot.example.service` as the active unit — it is the
ready-made non-root profile (`User=vpn-bot`, `Group=vpn-bot`, `ProtectSystem=strict`,
`ReadWritePaths`). The shipped `deploy/vpn-bot.service` is the root+api default; if you
install from it instead, edit it to that non-root profile first. Then follow these steps:

1. Keep `/opt/vpn-service`, deploy files, `.env`, and `.venv` owned by root/operator and not writable by `vpn-bot`.
2. Create the `vpn-bot:vpn-bot` system identity.
3. Grant `vpn-bot` write access only to runtime state: `/opt/vpn-service/data`, `/opt/vpn-service/logs` if file logs are enabled, and `/run/vpn-bot` created by systemd.
4. Install fixed helpers under `/usr/local/sbin` and install `/etc/sudoers.d/vpn-bot` with only those helper entrypoints.
5. Enable `PRIVILEGE_HELPERS_ENABLED=true`.
6. Install `deploy/vpn-bot.nonroot.example.service` as `/etc/systemd/system/vpn-bot.service` — the ready-made non-root unit.

Use `XRAY_APPLY_MODE=restart` (or `reload`) in this model; api mode is not honoured by the
helper. The full privilege-separation architecture is documented in
[`security/privilege-separation-plan.md`](security/privilege-separation-plan.md) and the helper
contracts in [`../deploy/helpers/README.md`](../deploy/helpers/README.md).

Fresh install outline:

```bash
sudo install -o root -g root -m 0755 -d /opt/vpn-service
sudo git clone https://github.com/Egor051/vpnbot.git /opt/vpn-service
cd /opt/vpn-service

sudo python3 -m venv .venv
sudo /opt/vpn-service/.venv/bin/pip install --require-hashes -r constraints-hashed.txt

sudo deploy/create-vpn-bot-user.sh
sudo install -o vpn-bot -g vpn-bot -m 0700 -d /opt/vpn-service/data /opt/vpn-service/logs
sudo install -o root -g root -m 0600 .env.example .env
sudoedit .env
```

Helper and sudoers install:

```bash
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-socks5-user /usr/local/sbin/vpn-bot-socks5-user
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-xray-apply /usr/local/sbin/vpn-bot-xray-apply
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-awg-apply /usr/local/sbin/vpn-bot-awg-apply
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-mtproxy-apply /usr/local/sbin/vpn-bot-mtproxy-apply
sudo install -o root -g root -m 0440 deploy/sudoers.d/vpn-bot.example /etc/sudoers.d/vpn-bot
sudo visudo -cf /etc/sudoers.d/vpn-bot
```

Install and start the systemd service:

```bash
python deploy/check-nonroot-helper-mode.py
sudo cp deploy/vpn-bot.nonroot.example.service /etc/systemd/system/vpn-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now vpn-bot
sudo systemctl status vpn-bot
python deploy/check-nonroot-helper-mode.py
```

Do not recursively chown the whole application tree to a login user for production. Do not
make the repository checkout, deploy files, or `.venv` writable by `vpn-bot`; a compromised
bot process must not be able to rewrite its own code, dependencies, units, or helper source.

If `MTPROTO_MODE=managed` is enabled, keep `/etc/mtproxy/vpn-bot` root-owned and
helper-managed. Do not grant `vpn-bot.service` runtime write access to `/etc/systemd/system`
or broad write access to `/etc/mtproxy`; install or update the MTProxy drop-in and wrapper
manually during deploy, then run `systemctl daemon-reload` outside the bot runtime.

## Hysteria2 data plane (`hy2_auth` endpoint)

Hysteria2 support is **disabled by default** and runs as a standalone data plane,
independent of `vpn-bot.service`. The bot only writes key rows to the database;
the actual handshake authentication is done by a separate process,
`hy2_auth`, that the `hysteria` server calls over loopback HTTP. Because that
process reads the **live** database, a revoke or delete takes effect on the very
next handshake — there is no apply step and no data-plane restart.

You install three things: the `hysteria` server, its HTTP-auth pointing at
`hy2_auth`, and the `vpnbot-hy2-auth.service` systemd unit.

### 1. Install the `hy2_auth` systemd unit

The unit has one name, `vpnbot-hy2-auth` (the repo file `deploy/vpnbot-hy2-auth.service`, the
default of `HYSTERIA2_AUTH_SERVICE_NAME`). With `HYSTERIA2_ENABLED=true` in `.env`, every
`scripts/redeploy.sh` installs that file **verbatim** as `${HYSTERIA2_AUTH_SERVICE_NAME}.service`
(a host that chose another name keeps it), restarts the sidecar with it when it was running, and
rolls the file back with the rest of a failed deploy. The first time, enable it once:

```bash
sudo systemctl enable --now vpnbot-hy2-auth
```

(Before the first deploy with Hysteria2 enabled, install the file by hand instead:
`sudo install -m0644 deploy/vpnbot-hy2-auth.service /etc/systemd/system/` and
`sudo systemctl daemon-reload`.)

The unit runs `python -m hy2_auth` from the project venv, reads the same
`/opt/vpn-service/.env`, binds **loopback only** (`HYSTERIA2_AUTH_LISTEN`,
default `127.0.0.1:8444`), and opens the database **read-only** (`mode=ro`). It
runs no sudo helpers, so it is fully hardened (`NoNewPrivileges=yes`,
`ProtectSystem=strict`, a `@system-service` syscall filter, etc.) and must keep
running even when `vpn-bot.service` is down.

> **WAL / `ReadWritePaths` (required).** The bot keeps `vpn.db` in WAL mode, and a
> WAL *reader* must be able to write the shared-memory index (`-shm`) and the
> `-wal` sidecar — even though it only ever reads rows. The unit therefore grants
> `ReadWritePaths=/opt/vpn-service/data` (not `ReadOnlyPaths`); with a read-only
> data directory SQLite cannot open those sidecars and fails with
> `unable to open database file` / `SQLITE_CANTOPEN`, rejecting every handshake.
> This does **not** loosen the read-only guarantee on the data itself: the
> application opens the connection with `mode=ro`, so any write to the main DB
> still raises — the read-write grant only covers the WAL sidecars.

### 2. Point the `hysteria` server at the endpoint

`deploy/hysteria/config.yaml` is the tracked source of truth for
`/etc/hysteria/config.yaml` — plain QUIC on UDP/443 (no salamander
obfuscation). `tls.cert`/`tls.key` point at a valid Let's Encrypt cert for the
server's domain, issued and renewed by `acme.sh` (DNS-01 through Cloudflare,
`dns_cf`). Once the domain is adopted in «🔐 Сертификат и DNS» these paths are the
`hysteria` reader of `vpn-bot-cert`'s registry: acme.sh's reloadcmd is
`vpn-bot-cert deploy`, which lays the pair out and restarts `hysteria-server`
([certificate.md](certificate.md)); before that the hand-made `--install-cert`
and its reloadcmd do it. No manual cert/key edits are needed.

**Never `cp` the repo file in directly** — its `trafficStats.secret` is a
placeholder, and a bare copy overwrites the live stats secret, so
`hysteria-server` starts rejecting the bot's stats/online/kick calls with 401
(silently — the data plane itself still starts fine). Install it with:

```bash
sudo bash deploy/hysteria/install-config.sh
```

This copies `deploy/hysteria/config.yaml` to `/etc/hysteria/config.yaml` and
injects `HYSTERIA2_STATS_SECRET` from `.env` into the placeholder, so the
installed file always carries the real secret — see
[2b](#2b-optional-enable-the-traffic-stats-api--traffic-online-revoke-kick)
below for that variable (the installer fails closed if it is missing from
`.env`). It never restarts `hysteria-server`.

`HYSTERIA2_PORT` in `.env` must equal the `listen` port in the config — the
bot only builds client links from `HYSTERIA2_PORT`, it does not template or
apply this file. Run `deploy/hysteria/preflight-udp443.sh` before restarting
the service (fails closed if UDP/443 is held by a non-hysteria process;
TCP/443, i.e. Xray, is ignored). Start `hysteria-server.service` after
`vpnbot-hy2-auth` (the unit declares `Before=hysteria-server.service`).

### 2b. (Optional) Enable the Traffic Stats API — traffic, online, revoke-kick

Per-key traffic counters, the online-clients count and immediate session
termination on revoke require the Hysteria2 **Traffic Stats API** — a separate
authenticated HTTP server that `hysteria-server` exposes itself, already
declared in `deploy/hysteria/config.yaml`:

```yaml
trafficStats:
  listen: 127.0.0.1:9999     # must equal HYSTERIA2_STATS_LISTEN (loopback only)
  secret: "<random-secret>"  # placeholder — install-config.sh fills it from HYSTERIA2_STATS_SECRET
```

Set `HYSTERIA2_STATS_SECRET` (and, if you changed the port,
`HYSTERIA2_STATS_LISTEN`) in `.env`, then (re-)run
`sudo bash deploy/hysteria/install-config.sh` to inject it. The bot only
*reads* this API and POSTs `/kick` until nobody is online with a key that was
revoked, deleted or has expired
([how](hysteria.md#an-open-session-after-a-revoke)).
Leave `HYSTERIA2_STATS_SECRET` empty to keep this disabled — `install-config.sh`
still installs the file (with a warning) — then hy2 keys simply show no
traffic/online, and a revoke blocks only new handshakes (the live session
survives until reconnect). See [Configuration → Hysteria2](configuration.md#hysteria2)
for all `HYSTERIA2_STATS_*` variables and `ANOMALY_HYSTERIA2_MAX_CONN`.

### 2c. (Optional) Masquerade decoy

`deploy/hysteria/config.yaml` also declares a masquerade — a reverse proxy, not a static dir:

```yaml
masquerade:
  type: proxy
  proxy:
    url: https://127.0.0.1:8443
    rewriteHost: false
    insecure: true
```

A probe that doesn't complete the Hysteria2 handshake is reverse-proxied to that local HTTPS
listener over the existing UDP/443 QUIC path, and served a real site instead of a reset. The
listener is the *same* loopback vhost Xray REALITY uses as its self-steal target, so both data
planes answer a probe with one docroot and there is no second copy to keep in step. The site
*content* is **not** tracked in this repo.

The older `masquerade.type: file` layout (serving `/etc/hysteria/masq`) is still supported by the
tooling but is no longer shipped, because it needs the docroot mirrored into a second directory.
On such a host that mirroring is
[`deploy/vpn-bot-decoy-freshen.sh`](../deploy/vpn-bot-decoy-freshen.sh), run from cron; under the
shipped proxy layout the same script detects `masquerade.type: proxy` and skips the mirror. See
[Hysteria2 → Keeping the decoy in step](hysteria.md#keeping-the-decoy-in-step-vpn-bot-decoy-freshensh).
`listenHTTP`/`listenHTTPS` are deliberately
**not** configured: those open separate plaintext TCP `:80`/`:443` listeners, and TCP/443 on this
host is already held by Xray REALITY.

### 3. Fail-closed behaviour and health

- The endpoint **always replies HTTP 200** with `{"ok": <bool>, "id": "<label>"}`
  so `hysteria` never sees a 5xx. `ok` is `false` for an unknown/revoked token,
  a malformed body, or a database fault — it always fails **closed**.
- A wrong token is logged quietly (debug); a database fault (locked, corrupt) is
  logged at **error** with a failure counter, so a broken data plane is visible
  in `journalctl -u vpnbot-hy2-auth` instead of hiding behind benign rejections.
- `GET /healthz` runs a probe read: **200** `{"ok": true}` when the database is
  readable, **503** `{"ok": false}` when it is not — usable by a watchdog or a
  manual `curl http://127.0.0.1:8444/healthz`.
- `scripts/deploy.sh` Phase 2 **restarts this unit** on every deploy when it was active
  beforehand (the unit name is read from `HYSTERIA2_AUTH_SERVICE_NAME`, so a renamed unit is
  still covered), so a change under `hy2_auth/` actually reaches the running process — no
  hand-restart afterwards. Because the endpoint is fail-closed, the few seconds it is down
  **reject every new Hysteria2 handshake**; established sessions are unaffected and clients
  retry, but this is one more reason to deploy in a low-traffic window. Full policy: [the
  runbook](operations.md#the-deploy-restarts-the-sidecar-units-too).

See [Configuration → Hysteria2](configuration.md#hysteria2) for the `.env`
variables, including `HYSTERIA2_INSECURE` (defaults to `false` — the server's
cert is valid, so clients don't need to skip TLS verification).

## Post-deploy smoke checklist (non-root helper mode)

These steps assume the non-root privilege-helper model (`User=vpn-bot`). In root+api mode
use `systemctl status vpn-bot` plus the bot's admin diagnostics instead (see the note after
the list).

1. `python deploy/check-nonroot-helper-mode.py` passes.
2. `systemctl show vpn-bot -p User -p Group -p RuntimeDirectory -p NoNewPrivileges -p ReadWritePaths` shows `vpn-bot`, `vpn-bot`, `vpn-bot`, no enabled `NoNewPrivileges`, and only the expected writable paths.
3. `sudo -u vpn-bot test ! -w /opt/vpn-service/.venv && sudo -u vpn-bot test ! -w /opt/vpn-service/deploy`.
4. `sudo visudo -cf /etc/sudoers.d/vpn-bot` passes and the file contains no `NOPASSWD: ALL`.
5. Issue/revoke one staging Xray or AWG key and one enabled proxy backend access, then check `journalctl -u vpn-bot -n 100 --no-pager` for helper errors or secret leakage.

> The `deploy/check-nonroot-helper-mode.py` checker is the **mandatory preflight and
> postflight** tool for the non-root privilege-helper model. In root+api mode it reports
> `FAIL: User=root`, which is expected — skip it and use `systemctl status vpn-bot` plus the
> bot's admin diagnostics instead. See [Operations → Healthcheck tool](operations.md).

## `deploy.sh`: the test gate, the Phase 1 stamp and the step markers

Neither role installs a revision whose tests did not pass. Usually [CI's verdict](#cis-verdict-instead-of-the-suite)
says so; without one, Phase 1 itself runs ruff, compileall and the whole pytest suite of that revision, in a test venv
under `/var/lib/vpn-bot-deploy/` (never the prod venv).
Both venvs are built hash-checked from `constraints-hashed.txt` (`pip install --require-hashes`,
like `install.sh`): the test venv in Phase 1, the prod venv in Phase 2 and in a version rollback.
Only a rollback target from before 2026-11-15, which has no `constraints-hashed.txt`, falls back to
`requirements.txt` + `constraints.txt` with a `WARN` (versions pinned, bytes not checked).

Phase 1 also refuses a `PYTHONOPTIMIZE` in `.env` (any value but empty or `0`) before it
changes anything. The bot, `vpn-bot-subscription` and `hy2-auth` read `.env` and refuse to start
under `python -O` / `PYTHONOPTIMIZE` (`utils/optimize_guard.py`, exit 78), because `-O` strips
the asserts that check their invariants.

### ensurepip

`python3 -m venv` needs `ensurepip`, which Debian and Ubuntu ship apart from `python3`, in
`python3.X-venv`. A fresh Ubuntu 24.04 relay stopped there («ensurepip is not available … apt
install python3.12-venv»): `scripts/install.sh --relay` never installed `python3-venv` (its relay
package list was `git ca-certificates curl nftables`; the main server's mode has always installed
it). Now:

- before the test venv is built (a relay needs one for the whole suite only), `deploy.sh` checks `python3 -m ensurepip --version`; when it is
  missing it installs `python3.X-venv` for the `python3` it found (`apt-get -y`,
  `DEBIAN_FRONTEND=noninteractive`, one `apt-get update` and a retry when the package index does
  not know it) and checks again — `CHECK=1` included: the gate cannot run without it and nothing of
  the deploy has changed yet. When it cannot be installed, the deploy stops right there with the
  command to run (`apt install python3.12-venv`), `reason=no_venv`;
- `install.sh --relay` installs `python3-venv` with the rest of the relay's packages.

### CI's verdict instead of the suite

GitHub has already run the whole suite on the very commit a server installs; repeating it on one vCPU takes over 40
minutes (he2, 2026-12-16). So Phase 1 asks in this order: [the stamp](#the-phase-1-stamp), CI's verdict, and only
without them the whole suite. `deploy/ci-verdict.py` asks, under `python3 -I`: `GET
/repos/<owner>/<repo>/actions/workflows/ci.yml/runs?event=push&branch=main&head_sha=<sha>`, no token, 15 seconds, two
tries at most, 1 MB at most, no redirects. Only a run with the commit's full sha, `event=push`, `head_branch=main` and
the same repository as its `head_repository` counts; of several, the one with the greatest `run_number`.

| CI's verdict | What the deploy does |
|---|---|
| passed | the suite is skipped, [the smoke](#the-smoke-and-the-migration-of-a-copy) runs instead: `[deploy:skip tests] CI green: run <id>, commit <sha12>` |
| still running | stop `ci_pending`, nothing changed. The bot shows the link to the run and «🔄 Проверить ещё раз» |
| only `Dependency Audit` failed | as «passed», with a `WARN` and `[deploy:warn ci_audit]`: an advisory about a pinned package is not about this version |
| anything else failed | stop `ci_failed`: up to three job names and the link to the run |
| no run, `cancelled`, `timed_out` and the rest; no network, the API's limit, a broken answer; `origin` not on github.com | the whole suite here, as before; the line `tests: the whole suite runs on this host — …` says why |

- The repository is that of `git remote get-url origin`. There is no setting for the API's address: nothing on a server
  can put another GitHub in its place.
- The verdict is asked before the test venv is built, so a stop comes at once.
- A red `Dependency Audit` is accepted only when the tests passed in the same run (or its job `already-tested` found
  this tree tested before). When the jobs of a failed run cannot be read, the tests count as failed.
- In `CHECK=1` both stops are findings: the other gates run to the end.
- `FORCE_TESTS=1` does not ask and always runs the suite.

### The smoke and the migration of a copy

CI runs on another machine. What it cannot know, the server checks itself, in the step `checks`, before any change;
every Python process gets an empty environment and [the memory limit of the tests](#the-memory-limit-of-the-phase-1-tests).

**The smoke** (`deploy/phase1-smoke.py`) runs only when CI's verdict took the suite's place. On the main server:
compileall of the runtime packages, and all their modules, `main` and `init_db` imported in one process. A relay runs
nothing of the bot, so there it needs neither a venv nor PyPI: `bash -n` for the bash helpers of the relay role, and the
Python ones compiled by the system's `python3 -I`. A failure is the stop `smoke`, `reason=checks`.

**The migration of a copy of the live database** (`deploy/db-migration-check.py`) runs on the main server only, in every
Phase 1, whatever way the tests passed; [a version rollback](#the-way-back-rollback_archive-rollback_list-deploy_rollback)
does not run it. A copy of `vpn.db` (`sqlite3 .backup`, a 0600 file in a 0700 directory under
`/var/lib/vpn-bot-deploy`, the free space checked first) goes through the new code's `Database.connect()` and
`bootstrap()`; then the schema version is the one the code needs, `PRAGMA integrity_check` is ok and
`foreign_key_check` finds nothing new. The directory goes on every way out; the live database, its `-wal`, `-shm` and
their owner stay as they were. A failure is the stop `db_migration`: its text has SQLite's error and the place in the
code, no data from the tables. A broken migration is found while the bot still runs: v33 (#269) passed Phase 1 and failed
after the bot had been stopped.

One test venv serves both ways. Its `.constraints-stamp` remembers the composition: `runtime` (`constraints-hashed.txt`
only) is enough for the smoke and the migration, `full` (`constraints-dev-hashed.txt` too) for the suite as well. A
`runtime` one is completed when the suite is needed.

### The Phase 1 stamp

The recommended flow is `CHECK=1`, then the deploy. A `CHECK=1` run whose **tests passed** writes
`/var/lib/vpn-bot-deploy/phase1-ok` (root, 0600, written atomically). The stamp vouches for one of two things: «CI is
green and the smoke passed» or «the suite passed here». Without it the deploy right after the check would ask GitHub
again and, were GitHub away just then, start 40 minutes of tests nobody expects. It is written also when another gate
would stop a deploy: a server that differs from the repository does not change the result of the tests
([drift.md](drift.md)):

```
version=1
sha=<the commit tested>
constraints=<sha256 of constraints-hashed.txt + constraints-dev-hashed.txt>
python=<python3 version>
role=<main|relay>
audit=red            # only when CI's Dependency Audit is red: the deploy repeats the warning
at=<epoch>
```

A real deploy of the same commit, constraints, `python3` and role within `PHASE1_STAMP_TTL`
seconds (default 7200) neither asks CI nor runs the suite or the smoke, and says on which stamp:

```
[deploy:skip tests] Phase 1 stamp: commit 61f291aeda88, role relay, written 2026-11-18 10:02:11 UTC (4 min ago)
[deploy] tests: SKIPPED — the Phase 1 stamp /var/lib/vpn-bot-deploy/phase1-ok vouches for them (…); FORCE_TESTS=1 runs them anyway
```

Every other Phase 1 gate, the migration of a copy of the database included, runs again as always — the stamp vouches for
the tests and nothing else.
A stamp that is not a regular file of root with mode 0600 is ignored with a `WARN`.
`FORCE_TESTS=1` always runs the tests; `PHASE1_STAMP_TTL=0` disables the stamp. `CHECK=1` itself relies on
the stamp only when asked to: `PHASE1_REUSE_STAMP=1` («⬆️ Обновить бота» does, so that checking again after a
fix does not start the tests anew). All three are forwarded by `redeploy.sh`:

```bash
sudo FORCE_TESTS=1 bash scripts/redeploy.sh
```

A relay deploying a release older than the stamp runs that release's `deploy.sh` (the handover),
which knows no stamp: it tests, as before.

### Flaky tests in Phase 1

he2 (one vCPU, v3.2.1): `1 failed, 5808 passed` — a progress test that raced the real clock — and
the relay's deploy stopped; ru1 passed the same tag. Now pytest's run is followed by ONE re-run of
**exactly** the tests that failed, and only then the gate decides:

- the full run is what it always was (`-q -p no:cacheprovider`; with the cache off `--lf` is out,
  so a 10-line plugin passed with `-p` writes every failed report's node id — exact, a
  parametrized id included, no parsing of pytest's text);
- it failed with pytest's **exit 1** (tests failed — never 2: interrupted / a collection error, 3,
  4, 5) and **at most 5** tests failed → only those run once more. **Green** → the gate passed: a
  loud `WARN` block «flaky: <node ids>» right there, the same in DEPLOY OK (`!! FLAKY TESTS …`,
  one id per line) and the marker `[deploy:warn flaky_tests] flaky: <node ids>`, which the bot
  shows with the result (`deploy_warnings`: «⬆️ Обновить агент», «⬆️ Обновить бота»). **Red** → it
  stops as before (`Phase 1 gate: pytest failed …`, `reason=tests`);
- more than 5 failures is a broken release, not a flake: it stops without a re-run.

`[deploy:tests total=N]` is printed again with the re-run added, so «done of total» never goes
past 100%. A flaky test is still a bug: fix it (the progress tests now run on a fake clock —
`tests/fake_timer.py`). A relay deploying a release older than this runs that release's
`deploy.sh` (the handover): no re-run.

### The memory limit of the Phase 1 tests

2026-12-04: one test's 80 MB node id grew pytest to 2160 MB on the 961 MiB main server. The
kernel's **global** OOM killer had to pick a victim (`CONSTRAINT_NONE`: the bot or xray could have
been it), systemd (`OOMPolicy=stop`, its default) stopped the whole `vpn-bot-deploy.service`,
`deploy.sh` never printed its result line, and the bot showed «Шаг деплоя: неизвестен». Now every
pytest of Phase 1 — the collection that counts the tests, the full run, the one re-run — runs in a
transient scope of its own:

```
systemd-run --scope --quiet --collect --unit=vpn-bot-deploy-tests-<pid>-<n>-<random> \
  -p MemoryMax=640M -p MemorySwapMax=512M -p OOMPolicy=continue -p BindsTo=vpn-bot-deploy.service -- …
```

- **The numbers.** The host has ~3 GB of virtual memory (961 MiB RAM + 2 GB swap), production
  holds ~1.2 GB of it; the tests get up to 640M + 512M = 1.15 GB. A healthy full run peaks at
  ~430–450 MB, and CI's budget (`PYTEST_RSS_BUDGET_MB` = 550 in the Makefile, `make test-rss`, see
  [CLAUDE.md](../CLAUDE.md)) is below this ceiling, so a test that grows is stopped in CI before a
  release. Both limits are knobs, forwarded by `redeploy.sh`: `PHASE1_TEST_MEMORY_MAX`
  (default `640M`), `PHASE1_TEST_SWAP_MAX` (default `512M`; `0` = no swap for the tests); a value
  that is not a size falls back to the default with a `WARN`.
- **First to the OOM killer.** pytest runs at `oom_score_adj` 1000 (with the limit and without):
  should the host still run out of memory, the kernel takes the tests, never the bot or xray.
- **What happens over the limit.** The kernel kills pytest inside its scope (`CONSTRAINT_MEMCG`);
  `OOMPolicy=continue` keeps the scope's small reader alive, and it reads the scope's own
  `memory.events` (`oom_kill`) and `memory.peak` — the verdict never rests on exit 137 alone.
  Phase 1 stops at once, **without the flaky re-run** (a test that eats the host's memory is no
  flake), `reason=tests_oom`, nothing changed:

  ```
  [deploy][FAIL] Phase 1 gate: the test that was running (test 2731 of 7203): tests/test_x.py::test_y
  [deploy][FAIL] Phase 1 gate: pytest went over its memory limit on origin/main at test 2731 of 7203 — MemoryMax=640M MemorySwapMax=512M, peak 640 MiB; killed in its own cgroup (production untouched), no re-run: not a flaky test. Phase 1 stopped, nothing was changed
  [deploy:result failed step=tests reason=tests_oom]
  ```

  The node id is the last test that STARTED (a hook of the Phase 1 plugin writes each one as it
  starts), cut at 200 characters; over the limit while collecting, it says «while collecting the
  tests». The bot shows: «Причина: тесты: превышен лимит памяти — pytest убит в своём cgroup (прод
  не затронут), без повтора…», «Шаг деплоя: тесты», «Тесты: превышен лимит памяти на тесте 2731 из
  7203: `tests/test_x.py::test_y`», «Лимит: MemoryMax=640M, MemorySwapMax=512M; пик: 640 MiB».
- **The tests' temporary files.** They go to a private directory of the run (`TMPDIR`), which `deploy.sh` removes
  however it ends, a stopped deploy included; a test that passed removes its own at once
  (`tmp_path_retention_policy` in `pyproject.toml`). The ~120 000 files of every run used to stay in
  `/tmp`, and the next boot deleted them ([reboot.md](reboot.md#what-takes-the-time-at-a-boot)).
- **Stopping the deploy still stops the tests.** The scope is outside the deploy unit's cgroup, so
  it is bound to it (`BindsTo=`): `systemctl stop vpn-bot-deploy` takes the tests down too. A
  `deploy.sh` run by hand from a shell has no unit to bind to.
- **The fallback.** No `systemd-run`, no cgroup v2 or no memory controller, a probe scope that does
  not start, or one without `memory.swap.max` (swap accounting off): the tests run as before,
  without the limit (still at `oom_score_adj` 1000), and the deploy is never failed over it — a
  `WARN` «tests: running WITHOUT a memory limit — <why>», the line `tests memory : NOT limited —
  <why>` in the PHASE 1 REPORT and `[deploy:warn tests_unlimited] <why>`, which the bot shows with
  the result («тесты шли без ограничения памяти …»).
- **The deploy unit itself.** `redeploy.sh` (`--pty` and `--pipe`) and the relay agent's
  `vpn-relay-update` / `vpn-relay-uninstall` units start with `-p OOMPolicy=continue`
  (`systemd.service(5)`, systemd ≥ 243; Ubuntu 24.04 has 255): an OOM kill of one process no longer
  makes systemd stop the unit with `deploy.sh` in it. And when a deploy still ends without a result
  line, «⬆️ Обновить бота» and «⬆️ Обновить агент» ask systemd (`systemctl show -p LoadState -p
  Result vpn-bot-deploy.service`, else the unit's journal since the start: «Failed with result
  'oom-kill'»): the bot then says «деплой убит нехваткой памяти (OOM)» instead of «шаг
  неизвестен» (`reason=oom_killed`, the waiter's own, like `timeout` and `stalled`).
- **No total limit on the wait.** «⬆️ Обновить бота» (plan's `CHECK=1` and apply) and «⬆️ Обновить
  агент» wait for the deploy for as long as it runs: on these 1 vCPU hosts Phase 1 with the whole suite runs over
  40 minutes, and a total limit only reported a slow deploy as failed while it went on (he2,
  2026-12-16: the relay agent's 2580 s ran out at test 7909 of 8167). The wait stops when the
  deploy prints nothing for 30 minutes (`DEPLOY_QUIET_LIMIT` / `UPDATE_QUIET_LIMIT`: pytest prints a
  character per test, and every test has its own limit) — `reason=stalled`, the deploy itself left
  running (`systemctl status vpn-bot-deploy`).

The real kernel and systemd run in CI: `tests/e2e/run_phase1_oom_e2e.sh` (job `phase1-oom-e2e`,
before every release and when `deploy.sh` changes).

### Step and result markers

`deploy.sh` prints machine-readable lines, never translated:

| Line | When |
|---|---|
| `[deploy:step <i>/<n> <name>]` | a step begins: `preflight`, `fetch`, `tests`, `checks`, `backup`, `install`, `restart`, `verify` (`CHECK=1`: the first four) |
| `[deploy:skip <name>] <why>` | a step is skipped (the tests, on a stamp or on [CI's verdict](#cis-verdict-instead-of-the-suite): `CI green: run <id>, commit <sha12>`) |
| `[deploy:tests total=<N>]` | the tests the gate collected (`pytest --collect-only`): the readers count pytest's result characters against it — «N/M» and the percentage in the bot |
| `[deploy:warn <code>] <text>` | a finding of a deploy that succeeded (`upstream_preexisting`: [relay.md](relay.md#what-scriptsredeploysh-does-on-a-relay); `flaky_tests`: [above](#flaky-tests-in-phase-1); `tests_unlimited`: [above](#the-memory-limit-of-the-phase-1-tests); `ci_audit`: [above](#cis-verdict-instead-of-the-suite); `conntrack_missing`: [failover.md](failover.md#on-the-relay-vpn-relay-failover)) |
| `[deploy:stop <code>] <JSON>` | a stop before any change: the code, the file, the hash of the difference, what the server and the repository have, without secrets; `CHECK=1` prints all of them ([the codes](drift.md#the-stop-codes)) |
| `[deploy:diff <code> <hash>] <file>` … `[deploy:diff end]` | the whole difference of that stop, its lines begin with `\| ` |
| `[deploy:result ok]` / `[deploy:result noop]` | green / nothing to deploy |
| `[deploy:result failed step=<name> reason=<class>]` | why it stopped — on every way out: a `FAIL`, an error under `set -e`, a rollback |

`<class>` is one of `busy` (another deploy holds the lock), `fetch`, `dns` / `egress` (git fetch failed
because the host resolves no names / reaches too few networks — [the network check](relay.md#when-the-relays-network-is-broken);
a fetch is tried 3 times on a network error first), `preflight` (a precondition
before the tests), `no_venv` (no ensurepip / the test venv cannot be built), `tests`, `tests_oom`
(pytest went over [its memory limit](#the-memory-limit-of-the-phase-1-tests)), `ci_pending` / `ci_failed`
([CI](#cis-verdict-instead-of-the-suite) still runs / failed), `checks` (a Phase 1 gate), `db_migration`
([a copy of the database](#the-smoke-and-the-migration-of-a-copy) did not migrate), `upstream` (a relay: the upstream stopped answering after the restart), `rolled_back`,
`failed`. A relay's handover starts the target's own `deploy.sh`, so the steps begin again: a reader
takes the last step line as the current one.

The bot reads them: «⬆️ Обновить агент» of a relay ([relay.md](relay.md#the-agent-vpn-relay-agent))
and «⬆️ Обновить бота» of the main server ([wizard.md](wizard.md#️-обновить-бота)) show the cause in
plain words, the step, the lines of the deploy log that tell it and where the full log is — not a bare
«failed». Both readers carry ONE classifier (the DEPLOY VERDICT block of `scripts/vpn-relay-agent` and
`scripts/wizard/vpn-bot-wizard-update`, pinned identical by `tests/test_deploy_verdict.py`); a
`deploy.sh` that predates the markers is classified from its text. A caller that predates them (a
relay agent before v3.2.1 hands only its one-line message) gets its step read from that text too —
a `[deploy:result …]` line in it, else its reason through `REASON_STEPS` (services/deploy_result.py,
the inverse of `deploy_fail_reason`, pinned by a test); when nothing tells it, the bot says «шаг
неизвестен» and marks no step. The cause, the step and the findings are said in the bot's language;
the lines of the deploy log are English and go into the collapsed «Технические подробности» there.

### The way back: `ROLLBACK_ARCHIVE`, `ROLLBACK_LIST`, `DEPLOY_ROLLBACK`

Every backup a deploy takes in `/var/backups/vpn-bot` gets a `.meta` next to it (`prev_sha` — the
version the archive holds, `schema`, `created`), rotated with it. The rotation (the `BACKUP_KEEP` newest
stay) runs only under the deploy lock: a deploy refused as busy deletes no archive, not even one a running
`ROLLBACK_ARCHIVE` restores from. On top of that backup the main server
goes back with `ROLLBACK_ARCHIVE=<backup>` (`ROLLBACK_LIST=1` lists them, read-only), a relay with
`DEPLOY_ROLLBACK=1 DEPLOY_REF=<release tag>` — both through the deploy's own functions; the wizard's
«↩️ Откатить версию» and a relay's «↩️ Откатить релиз» run them. Everything about it:
[version-rollback.md](version-rollback.md), [relay.md](relay.md#rolling-a-relay-back).
