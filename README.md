# VPN Telegram Bot

Telegram bot for self-hosted VPN access management on an Ubuntu VDS. The bot manages users,
access approval, Xray VLESS Reality keys, AmneziaWG keys, Hysteria2 keys, key
revocation/deletion, SOCKS5 and MTProto proxy access, audit records, and basic traffic
statistics — designed for a single-server deployment without Docker, Redis, PostgreSQL,
or a heavy ORM.

🇷🇺 Russian version: [README_RU.md](README_RU.md)

## Screenshots

| Admin panel | Key issuance |
|---|---|
| ![Admin panel](docs/images/admin-panel.png) | ![Key issuance](docs/images/key-issue.png) |

| Proxy section | WARP tunnel |
|---|---|
| ![Proxy section](docs/images/proxy-section.png) | ![WARP tunnel](docs/images/warp-panel.png) |

> Screenshots live in [`docs/images/`](docs/images/README.md).

## Contents

- [Quick Start](#quick-start)
- [Features](#features)
- [Architecture](#architecture)
- [Stack & Prerequisites](#stack--prerequisites)
- [Repository Layout](#repository-layout)
- [Security Warning](#security-warning)
- [Configuration](#configuration)
- [Deployment](#deployment)
- [Access Lifecycle Policy](#access-lifecycle-policy)
- [Backend Degraded Mode](#backend-degraded-mode)
- [Development](#development)
- [Database](#database)
- [Documentation](#documentation)
- [Project Status](#project-status)
- [License](#license)

## Quick Start

### Install on a fresh Ubuntu 24.04 server (one command)

Download the installer and its checksum from the latest release, verify, run — then
continue in Telegram:

```bash
curl -fsSLO https://github.com/Egor051/vpnbot/releases/latest/download/install.sh && curl -fsSLO https://github.com/Egor051/vpnbot/releases/latest/download/SHA256SUMS && sha256sum -c --ignore-missing SHA256SUMS && sudo bash install.sh
```

It asks for the mode and the bot token, installs the bot from the latest release tag, checks
it is really up, and prints a one-time link (and QR) that makes **you** the superadmin — no
Telegram ID to look up, `ADMIN_IDS` stays empty. Re-running it repairs the install without
touching `.env` or the database; `--reclaim` issues a new link. Never `curl … | bash` from a
branch. Details: **[docs/install.md](docs/install.md)**.

### Evaluation run from a checkout

Minimal run for evaluation (only `BOT_TOKEN` is required to start; with `ADMIN_IDS` empty use
the installer's claim link instead):

```bash
git clone https://github.com/Egor051/vpnbot.git
cd vpnbot
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r constraints-hashed.txt
cp .env.example .env
# Edit .env: set BOT_TOKEN (from BotFather) and ADMIN_IDS (your numeric Telegram ID).
python main.py
```

The bot starts in private-chat mode and accepts the admin(s) immediately. To actually issue
keys you also need a configured Xray and/or AmneziaWG backend on the server — see
[Configuration](#configuration) and the [Deployment guide](docs/deployment.md). For production,
follow the [Deployment](#deployment) section rather than this evaluation flow.

## Features

- Telegram user registration and access approval flow.
- Admin panel for pending requests, users, key issuance, audit, stats, announcements, backend diagnostics, protocol modules, and the WARP panel.
- Xray VLESS Reality key creation, config delivery, revocation, deletion, and startup reconciliation.
- AmneziaWG key creation, client config delivery, revocation, deletion, IP allocation, and startup reconciliation.
- Hysteria2 (apernet v2) key creation, link delivery, revocation, and deletion with **no data-plane restart**: a standalone `hy2_auth` HTTP endpoint authenticates handshakes against the live database, so revokes take effect on the next handshake. Disabled by default — see [Deployment](docs/deployment.md).
- Separate one-page Telegram section "Прокси" for SOCKS5/Dante auto-issue and Telegram MTProto Proxy links.
- MTProto supports `static` compatibility mode and `managed` mode with per-user secrets, safe apply, and rollback.
- Optional WARP outbound-IP masking module: server-side AmneziaWG (`out-warp`) tunnel that hides the server's outbound IP for selected "spy" apps, with automatic health-based fallback. Disabled by default — see [WARP](docs/warp.md).
- Maintenance mode: a superadmin can put the whole bot into maintenance from the admin panel — everyone except superadmins gets a maintenance banner and their updates are dropped; the state is persisted (`maintenance_settings`) and survives restarts.
- Real-time server-status panel (CPU, disk, network, online clients) with an optional detailed-view toggle.
- Roles: superadmins (from `ADMIN_IDS`) plus an in-bot **moderator** role for day-to-day user/request management — see [Access Lifecycle Policy](#access-lifecycle-policy).
- Ownership checks so users can view their own configs/stats; proxy (SOCKS5/MTProto) revoke/delete are admin-only, while VPN key (Xray/AWG/Hysteria2) revoke/delete are available to the key owner and to admins.
- Audit log with recursive masking for sensitive values.
- SQLite storage bootstrapped from `db/schema.sql` (baseline tables) with version migrations applied programmatically on startup and `db/indexes.sql` re-ensured afterwards, rotating local logs, and a systemd deployment unit.
- Background workers: key-expiry checks, traffic-stats sampling, Hysteria2 backend-health probing, anomaly detection, scheduled announcements, and encrypted off-site backups.

## Architecture

The bot is a single asyncio process (`main.py`) layered as Telegram handlers → business
services → SQLite repositories and backend adapters, plus a self-contained WARP module and a
set of background loops.

```mermaid
flowchart TD
    TG([Telegram]) <--> BOT["bot/ — handlers, keyboards, FSM, guards, middlewares"]
    BOT --> SVC["services/ — workflows & permissions"]
    SVC --> REPO["repositories/ — SQLite access layer"]
    SVC --> ADP["adapters/ — Xray, AWG, Dante, MTProxy, systemctl, shell"]
    REPO --> DB[(SQLite)]
    ADP --> XRAY[Xray VLESS Reality]
    ADP --> AWG[AmneziaWG]
    ADP --> DANTE[Dante SOCKS5]
    ADP --> MT[MTProxy]
    ADP --> HY2[Hysteria2 server + stats API]
    WARP["warp/ — out-warp tunnel + health monitor"] -. optional .-> AWG
    HY2AUTH["hy2_auth — Hysteria2 handshake auth<br/>(separate process)"] --> DB
    SVC -. background loops:<br/>stats, key-expiry, anomaly,<br/>announcements, off-site backup .-> SVC
```

- `bot/` parses updates, enforces guards (admin-only actions, private-chat-only), and renders keyboards/FSM flows.
- `services/` holds the workflows (access approval, key lifecycle, proxy issuance, backend health, etc.) and the permission checks.
- `repositories/` is the only layer that touches SQLite; `adapters/` is the only layer that touches Xray/AWG/Dante/MTProxy/Hysteria2/systemd, going through sudo helpers in non-root mode.
- `warp/` is an optional, self-contained module (tunnel, routes, split, health monitor).
- `hy2_auth/` is a standalone process (not the bot) that authenticates Hysteria2 handshakes against the live database over loopback and keeps working while the bot is down — see [Hysteria2](docs/hysteria.md).
- In non-root deployments, privileged backend mutations are isolated behind fixed sudo helpers — see [Privilege Separation](docs/security/privilege-separation-plan.md).

## Stack & Prerequisites

**Stack:** Python 3.12 · aiogram 3 · SQLite (aiosqlite) · python-dotenv · systemd ·
Xray VLESS Reality · AmneziaWG / WireGuard-compatible tooling · Hysteria2 (apernet v2).

**Prerequisites:**

- Ubuntu / Linux VDS.
- **Python 3.12** (the only supported runtime; dependency pinning targets 3.12.x).
- A Telegram bot token from BotFather and your numeric admin user ID(s).
- For VPN keys: an existing **Xray** (VLESS Reality) and/or **AmneziaWG** installation on the server.
- For **Hysteria2** keys (optional): a **hysteria** server (apernet v2) plus the standalone `hy2_auth` handshake-auth endpoint. Disabled by default — see [Hysteria2](docs/hysteria.md).
- For proxy backends (optional): **Dante** (SOCKS5) and/or **MTProxy** already installed and listening — the bot manages access, not installation.

## Repository Layout

```text
main.py                    # Bot entry point
init_db.py                 # SQLite schema bootstrap/migration entry point
requirements.txt           # Runtime dependencies (direct pins)
requirements-dev.txt       # Dev/test tools (ruff, mypy, pytest, pip-audit, pip-tools)
constraints-hashed.txt     # Hash-pinned runtime set: what every venv installs (make update-hashes)
constraints-dev-hashed.txt # Hash-pinned dev/test set: the runtime set plus the tools
constraints.txt            # The runtime pins without hashes, generated from constraints-hashed.txt
Makefile                   # The local gates, the same as CI's (make check, make test-rss, …)
.env.example               # Environment variable template
bot/                       # Telegram handlers, keyboards, FSM, formatting
i18n/                      # Interface strings (ru, en)
services/                  # Business workflows and permissions
repositories/              # SQLite access layer
models/                    # DTOs and enums shared by the layers
db/                        # Connection and migrations; schema.sql (baseline) and indexes.sql
adapters/                  # Xray, AWG, Hysteria2, MTProxy, Dante, Cloudflare DNS, systemctl, shell adapters
warp/                      # WARP outbound-IP masking module (tunnel, routes, health monitor)
hy2_auth/                  # Standalone Hysteria2 handshake-auth HTTP endpoint (separate process)
subscription_server/       # Standalone subscription endpoint, GET /sub/{token} (separate process)
config/                    # Environment parsing and validation (settings.py)
utils/                     # Formatting, logging, secret redaction, QR, TOTP
deploy/                    # systemd units, sudoers, root helpers (deploy/helpers/), nginx, relay and host files
scripts/                   # install.sh, redeploy.sh → deploy.sh, root helpers (vpn-bot-*, wizard/), WARP helpers
tests/                     # Regression and hardening tests (CI runs all of them; deploy.sh does when CI has no verdict)
docs/                      # Guides, as bilingual pairs (<name>.md + <name>.ru.md)
data/                      # The SQLite database's directory (/opt/vpn-service/data); ignored by git
```

## Security Warning

This project handles operational VPN and Telegram secrets. Never commit or publish:

- `.env` files, Telegram bot tokens, private/preshared keys.
- Real Xray Reality or AmneziaWG server/client configuration, or full VPN client configs.
- SQLite databases or dumps.
- Server IP addresses combined with credentials, or SSH/panel/hosting credentials.

Use `.env.example` only as a template. Keep production configuration on the server and outside
Git history. **Recommended BotFather setting:** disable adding this bot to groups — it is
designed for private chats only; group chats may expose user data, admin actions, or sensitive
operational messages.

## Configuration

Copy `.env.example` to `.env` and replace placeholders with values for your server. Only
`BOT_TOKEN` is required to start (`ADMIN_IDS` may be empty when the first superadmin claims the
bot with the installer's link — [docs/install.md](docs/install.md)); fill the relevant Xray, AWG,
or Hysteria2 values before issuing that key type.

| Variable | Required | Purpose |
|---|---|---|
| `BOT_TOKEN` | **Yes** | Telegram Bot API token from BotFather. 🔒 |
| `ADMIN_IDS` | No (empty) | Comma-separated Telegram user IDs with **superadmin** access. Additional moderators are assigned in-bot by a superadmin. Empty on an installer setup: the effective superadmins are `ADMIN_IDS` ∪ whoever claimed the bot with the one-time install link; any ID here makes the claim inert. |
| `BOT_LANGUAGE` | No (`ru`) | Bot UI language: `ru` or `en`. |
| `SQLITE_SYNCHRONOUS` | No (`FULL`) | SQLite durability mode; `FULL` is the safe control-plane default. |
| `XRAY_PUBLIC_HOST`, `XRAY_REALITY_PUBLIC_KEY`, `XRAY_SNI`, `XRAY_SHORT_ID` | For Xray keys | Reality connection parameters clients need. |
| `AWG_ENDPOINT_HOST`, `AWG_ENDPOINT_PORT`, `AWG_SERVER_PUBLIC_KEY` | For AWG keys | Public AmneziaWG endpoint shown in client configs. |
| `HYSTERIA2_HOST`, `HYSTERIA2_SNI` | For Hysteria2 keys | Public endpoint clients need. Plain QUIC on UDP/443 — `HYSTERIA2_OBFS_PASSWORD` is deprecated (salamander obfuscation was dropped). |

📖 **Every variable** (defaults, ranges, security notes, legacy aliases) is documented in
**[docs/configuration.md](docs/configuration.md)**. The copy-paste template with inline comments
is **[`.env.example`](.env.example)**.

## Deployment

The supplied systemd unit (`deploy/vpn-bot.service`) expects the project in `/opt/vpn-service`.
Two deployment models are supported:

- **Root deployment (current default — `XRAY_APPLY_MODE=api`, `User=root`).** Adds/removes keys in the running Xray, so nobody else's connection breaks ([exceptions](docs/deployment.md#open-connections-when-a-key-changes)). No sudo helpers needed.
- **Non-root deployment (privilege-helper mode, `User=vpn-bot`).** Hardened: every privileged backend change goes through fixed sudo helpers. Use `XRAY_APPLY_MODE=restart`/`reload` here.

> ⚠️ **`XRAY_APPLY_MODE=api` requires root and is incompatible with `PRIVILEGE_HELPERS_ENABLED=true`.**
> The bot refuses to start if both are set. `deploy/vpn-bot.service` is the authoritative source —
> every deploy overwrites the system unit from it, so switch models by editing the repo file, not
> the installed one. Full rationale and one-time Xray setup: **[docs/deployment.md](docs/deployment.md)**.

Step-by-step install (both models), the one-time Xray API setup, the post-deploy smoke
checklist, and day-2 operations live in:

- **[docs/install.md](docs/install.md)** — the one-command installer (`scripts/install.sh`) and the first-superadmin claim.
- **[docs/wizard.md](docs/wizard.md)** — the setup wizard in the admin panel (self-check, diagnostic dump, update) and the TOTP second factor.
- **[docs/certificate.md](docs/certificate.md)** — the TLS certificate (acme.sh issues, the bot lays it out to a registry of readers), the bot's one Cloudflare token and the DNS records it owns.
- **[docs/dns.md](docs/dns.md)** — «🌐 DNS-записи»: the token's zones and their records from the chat (A, AAAA, CNAME, TXT, MX), plan → apply → verify → rollback, the bot's own records protected, what depends on a record.
- **[docs/site.md](docs/site.md)** — the decoy site behind the REALITY self-steal and the Hysteria2 masquerade: deploy an archive from the bot, keep and revert versions, events that appear by a schedule, the spiderX pool that follows its pages.
- **[docs/ip-change.md](docs/ip-change.md)** — the hoster moved the main server to another IPv4: the drift detector, the wizard's «🌐 Смена IP» (plan → apply → verify from outside → rollback), direct links on a DNS name.
- **[docs/deployment.md](docs/deployment.md)** — install, both models, Xray API mode.
- **[docs/operations.md](docs/operations.md)** — runbook: health checks, backup/restore, degraded recovery, rollback.

### Deploy (`scripts/redeploy.sh` → `scripts/deploy.sh`)

Redeploy a backward-compatible change from `origin/main` with `scripts/redeploy.sh`, the
single entry point. It is a thin wrapper that fetches `origin/main`, re-executes itself as
`origin/main`'s copy when the checkout's copy differs (one line:
`redeploy: re-exec from origin/main (<sha>)`), extracts `deploy.sh` straight from tip-of-main
(never the working tree), and launches it detached under systemd
(`systemd-run --unit=vpn-bot-deploy`) so an SSH disconnect can never strand a half-finished
deploy. The versioned, idempotent `deploy.sh` does all the real work.

```bash
# 1. Inspect first (read-only Phase 1, no mutations) — then deploy.
sudo CHECK=1 bash scripts/redeploy.sh
sudo bash scripts/redeploy.sh

# FORCE=1 redeploys even when HEAD already equals origin/main:
sudo FORCE=1 bash scripts/redeploy.sh

# deploy.sh gate bypasses and tuning knobs go on the same command line, after sudo:
sudo ALLOW_BACKEND_CONFIG_DRIFT=1 bash scripts/redeploy.sh
```

`CHECK=1` maps to `deploy.sh`'s `PHASE1_ONLY=1`; `FORCE=1` is passed through. `deploy.sh` runs
under `systemd-run`, which does not inherit the caller's environment, so the wrapper forwards
an explicit allowlist (`DEPLOY_ENV_PASSTHROUGH` in `scripts/redeploy.sh`, the authority), each
name only when it is set and non-empty: every `ALLOW_*` gate bypass `deploy.sh` reads
(`ALLOW_MODEL_SWITCH`, `ALLOW_UNIT_DRIFT`, `ALLOW_BACKEND_CONFIG_DRIFT`, `ALLOW_SCHEMA_DOWNGRADE`,
`ALLOW_SSH_CHANGE`), `DRIFT_ACCEPTED` (which differences they may leave, [docs/drift.md](docs/drift.md)), the
timeouts `SCHEMA_WAIT_TIMEOUT` and `HY2_AUTH_BIND_TIMEOUT`, the Phase 1 test knobs `FORCE_TESTS`,
`PHASE1_STAMP_TTL`, `PHASE1_REUSE_STAMP`, `PHASE1_TEST_MEMORY_MAX` and `PHASE1_TEST_SWAP_MAX`,
`DEPLOY_REF` (the revision a relay deploys) and `ROLLBACK_ARCHIVE` / `DEPLOY_ROLLBACK` (a version
rollback, [docs/version-rollback.md](docs/version-rollback.md)). An `ALLOW_*` the wrapper does not know — a typo, or a new flag missing
from the list — stops it before it does anything, with the accepted names. The `deploy.sh env:`
line of its output names every forwarded variable, so a `CHECK=1` run already shows whether a
flag will reach the real deploy too. Put the variables after `sudo`: in `ALLOW_X=1 sudo bash …`
sudo's environment reset drops them.

The wrapper does **not** touch the out-of-repo `/usr/local/sbin` helpers — `deploy.sh` refreshes
those itself in Phase 2 (see below), so a plain redeploy keeps them in sync with the checkout.

<details><summary>Under the hood / no-wrapper fallback</summary>

`redeploy.sh` runs the equivalent of:

```bash
git -C /opt/vpn-service fetch origin main
# (here it re-executes as origin/main's scripts/redeploy.sh if the checkout's copy differs)
# A fresh root-only file with an unpredictable name — never a fixed path in /tmp, where
# another local account could have created it first and kept write access to what root runs.
DEPLOY_SH="$(sudo mktemp -p /root deploy.XXXXXXXX.sh)"
git -C /opt/vpn-service show origin/main:scripts/deploy.sh | sudo tee "$DEPLOY_SH" >/dev/null
sudo systemctl reset-failed vpn-bot-deploy 2>/dev/null || true
sudo systemd-run --unit=vpn-bot-deploy --collect --pty \
  env bash -c "bash $DEPLOY_SH 2>&1 | tee /root/deploy-$(date -u +%Y%m%dT%H%M%SZ).log"
```

For the inspection/force variants and any `deploy.sh` knob, put the assignments right after
`env` on the `systemd-run` line — `env PHASE1_ONLY=1`, `env FORCE=1`, `env ALLOW_X=1`:

```bash
sudo systemd-run --unit=vpn-bot-deploy --collect --pty \
  env ALLOW_BACKEND_CONFIG_DRIFT=1 bash -c "bash $DEPLOY_SH 2>&1 | tee /root/deploy-$(date -u +%Y%m%dT%H%M%SZ).log"
```

This is also the last resort when the wrapper cannot forward a flag. The `redeploy.sh` that runs
is `origin/main`'s: after the fetch, a checkout copy that differs from it re-executes as that
copy, so the names forwarded are the ones `origin/main` lists. A checkout from before that change
still runs its own copy; run `origin/main`'s by hand once
([docs/operations.md](docs/operations.md#which-copy-of-redeploysh-runs)).
</details>

> **Mandatory first step on a new host — `CHECK=1` (`PHASE1_ONLY=1`).** Before the
> *first* real deploy on any host, run the wrapper once in inspection mode. It
> executes the entire read-only Phase 1 (guards, lock, fetch, preconditions, CI's verdict for the
> commit — or ruff / compileall / pytest in an isolated worktree when it has none —, the migration of a
> copy of the live database, model detection, pre-flight
> matrix, model-switch gate, unit + sudoers asserts, unit-drift + helper-drift
> scan, `UNIT_SET` classification, and pre-state snapshot), prints a full report,
> and exits `0` **without entering Phase 2** — no `systemctl stop`, no
> config/unit/venv/helper mutations. It is independent of `FORCE` (it runs even
> when the checkout already matches `origin/main`).
>
> ```bash
> sudo CHECK=1 bash scripts/redeploy.sh
> ```
>
> Read the report before allowing a real deploy. It states, explicitly: the
> detected `MODE` and the facts it was derived from (incoming `User`, installed
> `User`, `.env`); the pre-flight matrix result; any unit drift together with
> the exact `install` / `systemctl` commands to apply it by hand; any
> out-of-repo `/usr/local/sbin` **helper drift** (informational only — a real
> deploy refreshes those helpers itself, so no manual step and no override knob);
> each
> `UNIT_SET` member's class (`normal` / `state-only` / `timer-backed` / `NOT
> INSTALLED (skipped)`) and its current `is-active`/`is-enabled`; a **loud**
> list of any `deploy/managed-units.list` names that are **not present on the
> host** (a configuration error — a wrong or renamed name silently drops a unit
> from the safety net, so fix `deploy/managed-units.list` to match the real
> names); and the WARP rollback-path facts (the routing table in decimal from
> `awg show <iface> fwmark` and the `ip rule from $WARP_SRC` check) so the
> rollback path is verified **before** a rollback ever needs it.

It is a no-op when the checkout already matches `origin/main` (`FORCE=1` overrides). *Before* touching
production it takes CI's verdict for the commit, or runs ruff/compileall/pytest itself in an isolated worktree when CI
has none ([docs/deployment.md](docs/deployment.md#cis-verdict-instead-of-the-suite)), migrates a copy of the live
database, detects the privilege model (api-root vs helper-nonroot) and refuses a unit↔`.env` mismatch with **zero
downtime**, backs up the DB and control-plane configs, and on any failed assertion rolls
back code, venv, DB, configs, and the unit — leaving the bot running. It also reinstalls any
out-of-repo `/usr/local/sbin` helper (e.g. `vpn-bot-warp-routes`) whose installed copy has
drifted from the checkout, and restarts `warp-routes.service` when that helper changed — so a
fixed helper can no longer keep running stale after a deploy. For the same reason it restarts
the **sidecar units that run the same code from their own units** — the subscription endpoint
and the Hysteria2 auth endpoint — whenever they were active before the deploy, so a change to
`subscription_server/` or `hy2_auth/` can no longer ship to the bot alone
([runbook](docs/operations.md#the-deploy-restarts-the-sidecar-units-too)); a rollback restarts
those same units again on the restored code. Before the bot starts on freshly installed
dependencies, the new venv must build the TLS context aiogram builds on its first request
(`ssl.create_default_context(cafile=certifi.where())`), or the deploy rolls back; and the live
checkout is always kept on local `main` (`git checkout -f -B main origin/main`), whatever branch
it was found on ([runbook](docs/operations.md#pre-deploy-checklist)). A unit-model change requires
`ALLOW_MODEL_SWITCH=1` (after the host has been migrated); pending changes to other
`deploy/*.service` units surface as a drift check (`ALLOW_UNIT_DRIFT=1` to override). Day-2
operations remain in [docs/operations.md](docs/operations.md).

> **Model authority & scope.** The `deploy/vpn-bot.service` shipped on `origin/main` is
> authoritative and defines the privilege model that gets installed. The script only
> performs a *backward-compatible, same-model* deploy: on a host whose installed model
> differs from what that unit declares (for example a helper-nonroot host against the
> default root+api unit), every run trips the model-switch gate and refuses at zero
> downtime. The `main` you deploy from must carry the unit for the model you actually run.
>
> **Rollback data window.** On a failed assertion the script restores the DB from the
> snapshot taken *before* the new code started. Any writes the new bot made while it was
> live during the post-start health checks are rolled back with it. The window is short
> (seconds), but it is not zero.

## Access Lifecycle Policy

**Roles.** Access is tiered:

- **Superadmin** — every ID in `ADMIN_IDS`, and whoever claimed the bot with the installer's link. Full control, including assigning/removing the moderator role and all backend and user actions.
- **Moderator** — assigned by a superadmin from the admin panel (there is no env var for it). Opens their panel with «🛡 Moderator panel» in the main menu (or `/moderator`). Can approve/reject access requests, block/unblock users, pause and resume their access, and manage users, but **cannot** assign/remove the moderator role, block another moderator or a superadmin, or manage another owner's keys/proxy access (that stays superadmin- or owner-only).
- **Approved user** — issues and manages their own keys/proxy access.
- **Pending user** — awaiting approval; **Blocked user** — bot access revoked.

- Approved users may create their own Xray/AWG/Hysteria2 keys, view their own active configs and stats, and edit their own key notes.
- Approved users may issue and view their own SOCKS5/MTProto proxy access when the backend is enabled.
- Revoke/delete of **VPN keys (Xray/AWG/Hysteria2)** is available **to the key owner and to admins**: the owner sees revoke/delete buttons for their own keys, and direct callbacks/service calls verify ownership (another user's key is rejected). Revoke/delete of **proxy access (SOCKS5/MTProto)** is **admin-only**.
- Blocking a user is a moderator/admin action: it blocks bot access and attempts to revoke active/problem VPN keys and proxy access (a moderator cannot block another moderator or a superadmin).
- In `MTPROTO_MODE=static`, blocking/revoking only deactivates the bot/SQLite record; a copied shared secret keeps working until the shared secret is rotated. In `MTPROTO_MODE=managed`, admin revoke removes that user's secret from the managed active list while other users remain active.

## Backend Degraded Mode

The bot marks a backend DEGRADED when reconciliation cannot prove that SQLite and the server
runtime are safe to mutate automatically. DEGRADED is backend-specific — e.g. Xray DEGRADED
blocks only Xray create/revoke/delete; other backends keep working unless they are also
DEGRADED. The admin panel's `Диагностика серверов` shows `OK`/`DEGRADED` per backend with a
non-secret reason. Xray, AWG and SOCKS5 are reconciled again in the background until they pass, with
one message about the fault and one about its end; the details for each backend are in
[docs/operations.md](docs/operations.md#degraded-recovery).

## Development

Install runtime and dev dependencies, then run the same gates as CI:

```bash
python -m pip install --require-hashes -r constraints-hashed.txt
python -m pip install --require-hashes -r constraints-dev-hashed.txt

make check                 # every gate below but test-rss, in one run
make lint                  # ruff, from the pinned .venv-lint/ (never PATH's ruff)
make compile               # python -m compileall .
make typecheck             # mypy --strict over MYPY_PATHS, the Makefile's one list
make typecheck-scripts     # mypy --strict over the extensionless Python helpers
make shellcheck            # the bash scripts (needs shellcheck on PATH)
make test                  # pytest, >= 71% coverage plus the per-layer floors
make audit                 # pip-audit over requirements + constraints
make audit-dev             # pip-audit over the dev/test set
make test-rss              # the suite as deploy.sh Phase 1 runs it, under the peak-RSS budget
```

GitHub Actions runs these gates without production secrets or live services. Contribution
workflow, dependency-update process (`make update-hashes`), and coding conventions are in
[CONTRIBUTING.md](CONTRIBUTING.md).

## Database

SQLite is the local storage backend; the default path is `/opt/vpn-service/data/vpn.db`.
`init_db.py` applies schema bootstrap/migrations, and the bot also bootstraps the database on
startup. Current tables:

- users and access: `users`, `user_limits`, `access_requests`, `claimed_superadmins`, `totp_credentials`,
  `totp_backup_codes`;
- keys and proxies: `vpn_keys`, `key_types`, `key_bundles`, `bundle_templates`, `routing_profiles`, `trial_key_requests`, `proxy_entries`,
  `proxy_accesses`;
- traffic: `vpn_key_traffic_stats`, `deleted_key_traffic_archive`, `traffic_hourly`;
- relays and DNS: `relays`, `server_policies`, `server_hidden_templates`, `relay_pairings`, `relay_names`, `dns_records`, `failover_names`;
- WARP: `warp_settings`, `warp_split_sources`, `warp_split_prefixes`, `warp_split_exclusions`,
  `warp_split_baseline`, `warp_split_pending`, `warp_split_runs`;
- the bot and the server: `audit_log`, `announcement_batches`, `announcement_deliveries`, `user_texts`, `user_text_flags`,
  `protocol_modules`, `server_status_settings`, `maintenance_settings`, `wizard_runs`.

`schema_meta` tracks the applied schema version internally.

## Documentation

| Document | What's inside |
|---|---|
| [docs/configuration.md](docs/configuration.md) | Complete environment-variable reference (all backends, WARP, legacy aliases). |
| [docs/deployment.md](docs/deployment.md) | Install steps for both models, Xray API mode, one-time server setup, smoke checklist. |
| [docs/operations.md](docs/operations.md) | Production runbook: health checks, backup/restore, degraded recovery, rollback, manual verification. |
| [docs/install.md](docs/install.md) | The one-command installer (`scripts/install.sh`) and the first superadmin's claim link. |
| [docs/first-setup.md](docs/first-setup.md) | «🧭 Первичная настройка»: from a fresh install with no protocol to a working server, step by step in Telegram. |
| [docs/protocol-install.md](docs/protocol-install.md) | Installing a protocol from the bot («📦 Установить» in the protocol modules): the wizard's `protocol` mode, its plan, verify and rollback. |
| [docs/protocol-uninstall.md](docs/protocol-uninstall.md) | Switching a protocol off in the bot versus removing it from the server. |
| [docs/subscription.md](docs/subscription.md) | The all-in-one subscription endpoint (`python -m subscription_server`, `GET /sub/{token}`): a bundle's keys as one subscription: links in base64, a config of Mihomo, of sing-box or of Xray, and a page for a browser; the support link and the announcement the apps show. |
| [docs/servers.md](docs/servers.md) | «🖥 Серверы»: what is handed out through main and through each relay — in subscriptions, hidden in which templates, single keys for whom, which protocols; the switches delete nothing; closing a server with its keys revoked (a plan naming who loses access, TOTP, a background run that survives a restart), one notice with a replacement, opening again. |
| [docs/access-limits.md](docs/access-limits.md) | The pause of a person, a subscription or a key, the traffic quota and the term: the admin's buttons, what stops an access and brings the same one back, what the person sees, what each backend does, when an expired key is revoked. |
| [docs/devices.md](docs/devices.md) | The device limit by HWID: what takes a place, the common limit and a person's own one, what an app gets instead of the servers, whom the limit leaves without a subscription, «📱 Устройства» of the admin and of the person, what is stored. |
| [docs/key-templates.md](docs/key-templates.md) | Subscription and key templates («🧩 Шаблоны»): «Базовая» / «Расширенная» and an admin's own ones, each editable (members × routes, the order, name templates with placeholders, {rand} stored per key, the description on the choice screen in two languages), the factory look, delete with a move, the single key types and who may issue them, who sees a template, «применить к существующим» and the move (a plan, then each subscription atomically, TOTP `key_templates_apply`). |
| [docs/user-texts.md](docs/user-texts.md) | The texts for the users: the rules, the greeting, the support contact, notifications and whole FAQ answers are the owner's own, in two languages, changed in «📢 Рассылки → ✏️ Тексты бота» and kept through an update; what is shown when there is none, marks and substitutions, how it is stored. |
| [docs/key-types.md](docs/key-types.md) | Own key types: a factory key type with settings of the client's side in the link (fingerprint, spiderX, the XHTTP mode, padding, POST, `xmux`), what each setting may be and what the server takes, where a change is seen, `{type}`, `own:<code>`, deleting. |
| [docs/routing.md](docs/routing.md) | «🧭 Маршрутизация»: the routing rules a subscription carries for Happ, INCY and v2rayTun — which sites go direct, through the VPN or nowhere; profiles by buttons, as text or from a `happ://routing/…` link; the default one, a template's own one, a person's switch; off after the deploy, how «off» reaches the apps. |
| [docs/geo-files.md](docs/geo-files.md) | «📦 Geo-файлы»: small `geoip.dat` and `geosite.dat` for those rules from this server, not 28 MB from GitHub — only the categories in use, your own categories, the schedule, the version before, the check of the public address, where a site goes; off after the deploy. |
| [docs/miniapp.md](docs/miniapp.md) | «🧩 Мини-апп»: the editor of the templates and of own key types as a page inside Telegram on GitHub Pages — what the owner switches on once, what the page gets and sends back, Telegram's limits, an own domain by a wizard, the way back. |
| [docs/zero-cli.md](docs/zero-cli.md) | Without a console: what is done from the bot, what the rescue bot does, what stays in the console and why |
| [docs/wizard.md](docs/wizard.md) | The setup wizard (fixed root helper modes in their own systemd unit: plan → apply → verify → rollback; self-check, diagnostic dump, update) and the superadmins' TOTP second factor, its emergency reset. |
| [docs/parameters.md](docs/parameters.md) | «⚙️ Параметры»: the thresholds, intervals, terms and limits of `.env` changed from the bot — a draft, one «before → after», one run that checks the file with the real `load_settings`, restarts what reads it and puts the previous one back when the bot does not come up. |
| [docs/drift.md](docs/drift.md) | «⚠️ Что разошлось»: an update stopped because the server differs from the repository — every stop with its code, both sides and the choices: «🔧 Привести к репозиторию» (a backup, a check, an automatic rollback) or «➡️ Оставить как есть и обновить» for one run. |
| [docs/repair.md](docs/repair.md) | «🔧 Починить» — the buttons under the self-check's report: a failed service, permissions, the bot's programs, the firewall, WARP, disk space; what is never started |
| [docs/fleet-update.md](docs/fleet-update.md) | «⬆️ Обновить все серверы» — the relays one after another and the main server last, one confirmation, one message that survives the bot's restart; the notice of a new release |
| [docs/rescue-bot.md](docs/rescue-bot.md) | «🛟 Бот-спасатель» — a second bot that writes when the main one does not work, shows the cause and the log, restarts it and rolls the version back |
| [docs/dns.md](docs/dns.md) | «🌐 DNS-записи»: zones → records → a record, plan → «✅ Применить» (TOTP `dns_record`) → verify → rollback, the bot's own records (🤖, a «это сломает …» step), what depends on a record (🔗), 429 backoff, the one service API over Cloudflare. |
| [docs/certificate.md](docs/certificate.md) | The TLS certificate: `vpn-bot-cert` (the registry of readers, atomic deploy with a rollback per group, issue / renew / adopt), «🔐 Сертификат и DNS», the bot's one Cloudflare token and the DNS records it owns (always `proxied=false`). |
| [docs/site.md](docs/site.md) | The decoy site: `vpn-bot-site` (an archive unpacked and checked in isolation, one atomic swap of the docroot, the last five versions kept, verify of every page over h2 with a rollback), «🌐 Сайт», `XRAY_SPIDER_X_POOL` following the site's pages. |
| [docs/backup-restore.md](docs/backup-restore.md) | A full backup, a restore, and moving the bot to a new server with one `install.sh` run. |
| [docs/version-rollback.md](docs/version-rollback.md) | Rolling the main server back to a deploy backup's version, and a relay back to its previous release. |
| [docs/core-update.md](docs/core-update.md) | Updating Xray / Hysteria2 to any release (a prerelease, a downgrade) or back to a binary the server kept, without a download; the minimum versions the live config needs; Xray's geodata; the live config tested with the new binary first, an atomic swap, verify (the running binary, the API, the journal), rollback; the optional new-version notice. |
| [docs/packages.md](docs/packages.md) | OS package updates from the bot on the main server and the relays: the daily check (a risk label and a consequence for each package, a broken apt source on a line of its own), the sets by label and what goes together, the order of the servers, the question for a neural network, the modes (manual / security automatically in a window), the notifications by level and unattended-upgrades, the pre-checks (the dpkg lock, dpkg --audit, disk, a relay's network), the noninteractive run with the changed conffiles kept, needrestart, the report, a reboot required and the amneziawg DKMS gate for a new kernel. |
| [docs/timezone.md](docs/timezone.md) | The time zone every time in the bot is shown and typed in (UTC+3 by default, another offset or an IANA zone; everything is stored in UTC and a change moves nothing), and the schedule screen: the upgrade window, the scheduled reboots of main and the relays, the backup, the daily checks, and why a window that meets a reboot is not accepted. |
| [docs/reality-rotation.md](docs/reality-rotation.md) | A new REALITY X25519 key and/or shortId, with a plan of what breaks before anything changes. |
| [docs/compromise.md](docs/compromise.md) | After a leak: one run rotates everything that may have leaked, one broadcast tells each affected user what to import again. |
| [docs/reboot.md](docs/reboot.md) | The safe reboot of the main server and the bot's report after every boot. |
| [docs/domain-change.md](docs/domain-change.md) | Moving the server to another domain: the wizard's `domain` mode, its plan, verify and rollback. |
| [docs/ip-change.md](docs/ip-change.md) | The main server's IP change: what depends on the address, the drift detector (`IP_DRIFT_CHECK_INTERVAL`), the `ipchange` mode (`.env`, the WARP anti-loop route, the bot's A records and failover set, the outside check through a relay's agent, the rollback), «🔗 Ссылки на DNS-имя» and «обновите ключ», a static netplan. |
| [docs/host-state.md](docs/host-state.md) | Host files outside the checkout: what deploy.sh installs, repairs and retires, what it only reports, `ALLOW_SSH_CHANGE`; whether they are in effect (host invariants: BEATEN / MISMATCH / LATENT, at deploy, at boot and daily). |
| [docs/hysteria.md](docs/hysteria.md) | Hysteria2 (apernet v2): data plane, `hy2_auth` endpoint, Traffic Stats API, health & recovery. |
| [docs/proxy.md](docs/proxy.md) | SOCKS5/Dante and MTProto (static + managed) deployment and recovery. |
| [docs/warp.md](docs/warp.md) | WARP outbound-IP masking: config format, install, proxy egress, selective-split. |
| [docs/xray-xhttp-inbound.md](docs/xray-xhttp-inbound.md) | One-time server-side setup for the VLESS XHTTP transport. |
| [docs/relay.md](docs/relay.md) | L4 relays ("via relay" keys): topology, DNS, one relay model (with or without an agent), the bot installing a relay by the root password or its own key, the command for the console, the relay screen in the admin panel, the health monitor, limitations. |
| [docs/failover.md](docs/failover.md) | «🛡 Отказоустойчивость»: the screen and the drill, internal (in Russia) and external relays, who forwards where, an internal relay that chooses its upstream, the DNS names the bot moves to a spare server and back, proxies and backup subscription URLs through a relay, the checks made from Russia. |
| [docs/releasing.md](docs/releasing.md) | Making a release: the release PR (the version, the changelog, the release text), what the `Release` workflow does after the merge, what to do when it fails. |
| [docs/backend-config-sync.md](docs/backend-config-sync.md) | The co-owned Xray/AmneziaWG configs: ownership split, tracked skeletons, drift gate, merge installer, bootstrap. |
| [docs/security/privilege-separation-plan.md](docs/security/privilege-separation-plan.md) | Non-root privilege-separation architecture and helper contracts. |

Russian mirrors are available as `*.ru.md` next to each document.

## Project Status

Early self-hosted project. It is usable as a focused VPN management bot, but production use
requires careful review, server-specific testing, operational backups, secret-handling
discipline, and hardening of the surrounding Xray/AWG/server setup.

## License

MIT License. See [LICENSE](LICENSE).

Third-party runtime dependencies retain their own licenses (all permissive —
MIT / MIT-CMU / MIT-0 / Apache-2.0 / BSD / MPL-2.0 / PSF — and compatible with MIT distribution).
