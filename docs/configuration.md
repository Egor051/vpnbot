# Configuration Reference

Complete reference for every environment variable parsed by `config/settings.py`.

The copy-paste template lives in [`.env.example`](../.env.example) (every variable is
also documented inline there). Copy it to `.env` and replace placeholders with values
for your server. `BOT_TOKEN` is required for startup; `ADMIN_IDS` may be empty, in which
case the first superadmin claims the bot with the deep link `scripts/install.sh` prints
([install.md](install.md)). Fill the relevant Xray or AWG values before issuing that key type.

Variables marked **Required** must be set before startup; variables not marked are
optional with the shown default.

> ⚠️ **Security-sensitive variables** are marked with 🔒. Never commit them; keep them on
> the server in `.env` (mode `0600`, root-only).

> 💡 The thresholds, intervals and terms are changed in the bot, without the server's console: «🛠 Обслуживание →
> ⚙️ Параметры» ([parameters.md](parameters.md)). It edits the same `.env`.

## Core

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `BOT_TOKEN` | **Yes** | — | Telegram Bot API token from BotFather. 🔒 | `123456:ABC-DEF...` |
| `ADMIN_IDS` | No | empty | Comma-separated Telegram user IDs with **superadmin** access. Additional moderators are assigned in-bot by a superadmin (no env var). Empty is allowed: the effective superadmins are `ADMIN_IDS` ∪ the users who claimed the bot with the one-time install link ([install.md](install.md#the-first-superadmin-claim)); with any ID here the claim is inert. With neither, the bot logs a loud `NO SUPERADMIN` warning at startup. | `123456,789012` |
| `DB_PATH` | No | `/opt/vpn-service/data/vpn.db` | Path to the SQLite database file — the file itself: a symlink at it or at its `-wal`/`-shm` is refused at startup (the data dir belongs to the reader user, and SQLite would write through such a link). | `/opt/vpn-service/data/vpn.db` |
| `SQLITE_SYNCHRONOUS` | No | `FULL` | SQLite synchronous mode: `FULL`, `NORMAL`, or `EXTRA`. `FULL` is safest. | `FULL` |
| `LOG_DIR` | No | `/opt/vpn-service/logs` | Directory for rotating log files. | `/opt/vpn-service/logs` |
| `BOT_LOCK_PATH` | No | `/run/vpn-bot/vpn-bot.lock` | Path to the single-instance PID lock file. | `/run/vpn-bot/vpn-bot.lock` |
| `BOT_DROP_PENDING_UPDATES` | No | `false` | Drop queued Telegram updates on startup. Useful after downtime. | `false` |
| `TELEGRAM_API_BASE` | No | empty (`api.telegram.org`) | Bot API server base URL, for a local Bot API server or the installer's CI mock. `https`, or `http` only towards a loopback host (the token travels in every request path); no query, fragment or credentials. | `http://127.0.0.1:8081` |
| `CLOUDFLARE_API_BASE` | No | empty (`api.cloudflare.com/client/v4`) | Cloudflare API base URL of the bot's DNS (services/dns.py), for the first setup's CI mock ([first-setup.md](first-setup.md)). `https`, or `http` only towards a loopback host (the token travels in every request); no query, fragment or credentials. | `http://127.0.0.1:8082/client/v4` |
| `BOT_LANGUAGE` | No | `ru` | Bot UI language. Supported: `ru`, `en`. | `ru` |
| `AUDIT_RETENTION_DAYS` | No | `180` | Days to retain audit log entries (0 = forever, max 3650). | `180` |
| `CONFIG_BACKUP_KEEP_LAST` | No | `20` | Number of config backups to keep per backend config file (1–500): AmneziaWG and the other backends. Xray has its own `XRAY_CONFIG_BACKUP_KEEP`. | `20` |
| `XRAY_CONFIG_BACKUP_KEEP` | No | `10` | Number of `config.json` backups the Xray adapter keeps (1–500). Pruned after each **successful** change, and only files with the adapter's own name `config.json.<stamp>.<ns>.<token>.bak` — your own `config.json.*.bak` copies and the privileged helper's `config.json.<ns>.bak` are never touched (the helper keeps the newest 10 of its own itself). A failed cleanup is a WARNING in the bot log, never a failed key operation. | `10` |

## Health Endpoint

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `HEALTH_HOST` | No | `127.0.0.1` | Host for the optional HTTP health endpoint. | `127.0.0.1` |
| `HEALTH_PORT` | No | _(disabled)_ | Port for the HTTP health endpoint. Omit to disable. | `8080` |

## Privilege Helpers (non-root deployment)

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `PRIVILEGE_HELPERS_ENABLED` | No | `false` | Enable non-root deployment via sudo helpers. Incompatible with `XRAY_APPLY_MODE=api`. | `false` |
| `HELPER_STAGING_ROOT` | No | `/run/vpn-bot` | Root directory for staging files passed to sudo helpers. | `/run/vpn-bot` |
| `SOCKS5_USER_HELPER_PATH` | No | `/usr/local/sbin/vpn-bot-socks5-user` | Absolute path to the SOCKS5 user management sudo helper. | `/usr/local/sbin/vpn-bot-socks5-user` |
| `XRAY_APPLY_HELPER_PATH` | No | `/usr/local/sbin/vpn-bot-xray-apply` | Absolute path to the Xray config apply sudo helper. | `/usr/local/sbin/vpn-bot-xray-apply` |
| `AWG_APPLY_HELPER_PATH` | No | `/usr/local/sbin/vpn-bot-awg-apply` | Absolute path to the AWG config apply sudo helper. | `/usr/local/sbin/vpn-bot-awg-apply` |
| `MTPROTO_APPLY_HELPER_PATH` | No | `/usr/local/sbin/vpn-bot-mtproxy-apply` | Absolute path to the MTProto apply sudo helper. | `/usr/local/sbin/vpn-bot-mtproxy-apply` |
| `PROTOCOL_UNINSTALL_HELPER_PATH` | No | root model: the checkout's `deploy/helpers/vpn-bot-protocol-uninstall`; helper mode: `/usr/local/sbin/vpn-bot-protocol-uninstall` | Absolute path to the root helper that removes a protocol from the host ("Disable and remove from the server" in Protocol modules, see [protocol-uninstall.md](protocol-uninstall.md)). Leave unset unless the helper lives elsewhere. | `/usr/local/sbin/vpn-bot-protocol-uninstall` |
| `XRAY_HELPER_STAGING_DIR` | No | `$HELPER_STAGING_ROOT/xray` | Staging directory for Xray helper files. | `/run/vpn-bot/xray` |
| `AWG_HELPER_STAGING_DIR` | No | `$HELPER_STAGING_ROOT/awg` | Staging directory for AWG helper files. | `/run/vpn-bot/awg` |
| `MTPROTO_HELPER_STAGING_DIR` | No | `$HELPER_STAGING_ROOT/mtproxy` | Staging directory for MTProto helper files. | `/run/vpn-bot/mtproxy` |

## Xray VLESS Reality

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `XRAY_CONFIG_PATH` | No | `/usr/local/etc/xray/config.json` | Path to the Xray config file. | `/usr/local/etc/xray/config.json` |
| `XRAY_SERVICE_NAME` | No | `xray` | systemd service name for Xray. | `xray` |
| `XRAY_APPLY_MODE` | No | `api` | How to apply Xray config changes: `restart`, `reload`, or `api`. Default `api`: root deployment, keys change in the running Xray and nobody else's connection breaks ([the exceptions](deployment.md#open-connections-when-a-key-changes)). `api` requires root and is incompatible with helpers; use `restart`/`reload` with the non-root privilege-helper model. | `api` |
| `XRAY_INBOUND_TAG` | No* | _(first inbound)_ | Tag of the VLESS inbound in `config.json`. Required for `api` mode. | `vless-in` |
| `XRAY_PUBLIC_HOST` | No* | — | Public hostname/IP clients use to connect. Required to issue keys. | `vpn.example.com` |
| `XRAY_PUBLIC_PORT` | No | `443` | Public TCP port for VLESS connections. | `443` |
| `XRAY_REALITY_PUBLIC_KEY` | No* | — | Xray Reality public key (base64url). Required to issue keys. | `ABC123...` |
| `XRAY_SNI` | No* | — | SNI (Server Name Indication) for Reality. Required to issue keys. | `www.microsoft.com` |
| `XRAY_FLOW` | No | `xtls-rprx-vision` | VLESS flow control. | `xtls-rprx-vision` |
| `XRAY_FINGERPRINT` | No | `chrome` | Global fallback TLS fingerprint (the key-creation flow lets the user pick per key). One of: `firefox`, `chrome`, `safari`. A name offered before does not stop the bot: it runs with `chrome` and logs a WARNING. See the note below. | `chrome` |
| `XRAY_NETWORK_TYPE` | No | `tcp` | Network type: `tcp` or `raw`. | `tcp` |
| `XRAY_SHORT_ID` | No* | — | Hex short ID of even length, up to 16 characters. Required if `XRAY_MANAGE_SHORT_IDS=false`. | `abcd1234` |
| `XRAY_MANAGE_SHORT_IDS` | No | `false` | Let the bot manage short IDs automatically: every new VLESS TCP key gets its own. With `XRAY_APPLY_MODE=api` a shortId added or removed with a key rebuilds the inbound through the API (`rmi` + `adi`), no reload of Xray (the shipped unit has no `ExecReload=`). **On Xray 26.12.22 that ends the open connections of everybody on the inbound** ([details](deployment.md#open-connections-when-a-key-changes)). If the API step fails, the change is applied through `systemctl restart`, with a WARNING. | `false` |
| `XRAY_ALLOW_RESTART_ON_ROLLBACK` | No | `false` | Allow service restart during config rollback. | `false` |
| `XRAY_STATS_SERVER` | No* | — | Address of the Xray gRPC stats/API server. Required for `api` mode. | `127.0.0.1:10085` |
| `XRAY_STATS_INTERVAL` | No | `60` | Background Xray traffic stats sampling interval in seconds (0–3600; 0 disables). `statsquery` is read without `-reset` (non-destructive), so manual stat views poll it live; this loop only keeps the cache warm between them so the dashboard stays fresh without user interaction. | `60` |
| `XRAY_XHTTP_ENABLED` | No | `false` | Enable a second VLESS transport (XHTTP) reached via `vless-in`'s REALITY catch-all fallback to a loopback inbound. When on, key creation offers VLESS TCP / VLESS XHTTP. | `false` |
| `XRAY_XHTTP_INBOUND_TAG` | No* | `vless-xhttp-reality` | Tag of the loopback XHTTP fallback-dest inbound in `config.json` (must differ from `XRAY_INBOUND_TAG`). Required when `XRAY_XHTTP_ENABLED=true`. | `vless-xhttp-reality` |
| `XRAY_XHTTP_PORT` | No | `8443` | Retained for back-compat; **not** used to build VLESS XHTTP links. The link rides `vless-in`'s public port (`XRAY_PUBLIC_PORT`); the XHTTP inbound listens on loopback as the REALITY fallback dest. | `8001` |
| `XRAY_XHTTP_PATH` | No | `/v1/messages/stream` | XHTTP path used in VLESS XHTTP links; must match the inbound's `xhttpSettings.path` (validated on the inbound, not in the fallback). | `/v1/messages/stream` |
| `XRAY_XHTTP_MODE` | No | `stream-one` | Client-side XHTTP mode in VLESS XHTTP links: `auto`, `packet-up`, `stream-up`, `stream-one`. Default `stream-one` (single full-duplex h2 session, cleanest for direct REALITY); `packet-up` is switchable for throttling on long sessions or CDN passthrough. | `stream-one` |
| `XRAY_SPIDER_X_POOL` | No | _(empty)_ | Per-key REALITY spiderX (`spx`) pool: comma-separated paths, each starting with `/`. Empty = `spx` not emitted (default). See the note below. | `/,/api,/blog/` |
| `XRAY_SPIDER_X_ROTATION_HOURS` | No | `0` | Rotation period (hours, `0`–`720`) of `spx` for the VLESS children of an all-in-one subscription. `0` = off: every link carries the stored per-key value. Inert while `XRAY_SPIDER_X_POOL` is empty. Standalone keys are never rotated. See the note below. | `24` |
| `XRAY_ACCESS_LOG_PATH` | No | _(empty)_ | Path to the Xray access log for anomaly detection. Leave empty to disable. | `/var/log/xray/access.log` |

_Legacy aliases accepted: `XRAY_SERVER_ADDRESS` (= `XRAY_PUBLIC_HOST`), `XRAY_SERVER_PORT` (= `XRAY_PUBLIC_PORT`), `XRAY_PUBLIC_KEY` (= `XRAY_REALITY_PUBLIC_KEY`), `XRAY_SERVER_NAME` (= `XRAY_SNI`)._

> The one-time, server-side topology for the VLESS XHTTP transport is documented in
> [`xray-xhttp-inbound.md`](xray-xhttp-inbound.md). VLESS XHTTP has no public port of its
> own: `vless-in` (`:443`) terminates REALITY and forwards via a **default catch-all**
> `fallback` to a loopback XHTTP inbound where the path is validated. A path-based fallback
> does **not** match HTTP/2 XHTTP (the h2 `:path` lives in HPACK), so the catch-all is
> mandatory.

> **Per-key transport profiles.** `XRAY_XHTTP_MODE` sets the client `mode` for the
> **base** profile only. The VLESS XHTTP key-creation flow offers three client-side
> profiles — **base** / **multi** (multi-connection) / **antisib** (anti-blocking) —
> that override the mode and add `xhttpSettings.extra` tuning in the generated link
> (no server-side change; the profile is stored per key). See
> [`xray-xhttp-inbound.md`](xray-xhttp-inbound.md#client-transport-profiles-vless-xhttp).

> **TLS fingerprints (`XRAY_FINGERPRINT`, the choice at a key, `fingerprint` of an
> [own key type](key-types.md)).** The **app** resolves the name in a link (`fp=`): its core sends
> the ClientHello of that browser. REALITY of Xray refuses, since v26.9.9, a hello without an
> X25519MLKEM768 key share, and the bot installs v26.12.22. It offers the names whose hello has one:
>
> - `chrome` — in apps with an Xray core of v25.6.8 and later;
> - `firefox` and `safari` — in apps with an Xray core of v26.3.27 and later.
>
> Mihomo sends that key share only when its config says so. The [Mihomo format](subscription.md#the-formats)
> of a subscription does, a plain `vless://` link does not: by a link Mihomo v1.19.36 connects to such a
> server with none of the names.
>
> The other names offered before are gone. `ios`, `edge`, `qq`, `android` and `360` are refused in
> every app, and no core knows `randomizedalpn`. `random`, `randomized` and `randomizednoalpn` are
> thrown anew at every start of the app: the same key connects today and does not tomorrow. The list
> `random` picks from is safe in v26.12.22 only, up to v26.11.9 it is not.
>
> **Keys, own types and an `.env` with such a name keep working without a new key.** It counts as
> «not chosen», and the link gets the next choice: of the type, of the key, `XRAY_FINGERPRINT`, else
> `chrome`. Nothing stored is rewritten. A subscription hands out the new link at its next update; a
> single key has to be copied from the bot anew. The list is `utils/fingerprints.py`; CI connects with
> each of its names through the core the bot installs (`tests/e2e/check_fingerprints.py`).

> **Per-key spiderX (`XRAY_SPIDER_X_POOL`).** spiderX is a purely **client-side**
> REALITY parameter: it is emitted into VLESS client links as `&spx=<url-encoded>`
> and is **never** written to the server inbound — `config.json` is untouched and
> xray is not restarted. XTLS recommends a value unique per client, so instead of a
> global constant each key draws a value from this pool, picked **deterministically**
> by hashing the key UUID (so it is stable across restarts and reproducible). The
> value is stored per key in the `vpn_keys.spider_x` column (nullable; `NULL` = not
> emitted, full backward compatibility with pre-existing keys). Leaving the variable
> empty or unset changes nothing. When set, existing xray keys are **backfilled** on
> the next startup (idempotent; already-assigned values are never overwritten), so it
> can be enabled at any time — not only at the initial v31 upgrade. Every entry must
> start with `/` (validated at startup). While the pool is in use, a deploy of the decoy
> site from «🧙 Мастер настройки → 🌐 Сайт» sets it to the new site's pages and re-lays the
> keys whose stored value the site no longer has — the backfill itself still never
> overwrites ([site.md](site.md#spiderx-follows-the-site)).

> **spiderX rotation for subscription children (`XRAY_SPIDER_X_ROTATION_HOURS`).** With
> the default `0` nothing changes: every VLESS link — standalone or inside a subscription —
> carries the stored `vpn_keys.spider_x`, byte-for-byte. With a value `> 0` (and a non-empty
> pool), the VLESS children of an all-in-one bundle instead carry a value that **walks the
> pool over time**, one entry per period (`24` = daily):
>
> - each key walks the pool in its own order, `sorted(pool, key=sha256(f"{uuid}|{path}"))`,
>   from its own offset `start = sha256(f"{uuid}|start") % len(pool)`;
> - each key switches at its own second of the period,
>   `phase = sha256(f"{uuid}|phase") % period`, so a subscription's keys never flip together;
> - at unix time `now` the value is `order[(start + (now + phase) // period) % len(pool)]` —
>   two adjacent periods never repeat a value, and any `len(pool)` consecutive periods visit
>   the whole pool. A one-entry pool is a constant; duplicate pool entries are ignored.
>
> Every input is a SHA-256 of the key UUID (never Python's per-process `hash()`, never
> `random`), so the subscription endpoint and the bot — two separate processes — render the
> **same value for the same key at the same second**. The value is computed when the link is
> rendered and is **never stored**: no DB write, no background task, no schema change, and
> `vpn_keys.spider_x` keeps its role (the value with rotation off, and the only value a
> standalone key ever uses). Which keys rotate is decided by what is being rendered, not by
> a key field: the subscription renderer knows every key it serves is a bundle child; the
> bot's «Config» screen for a single key asks the database whether a bundle owns that row
> (the same predicate the key list hides bundle children with), and only while rotation is
> on. Hysteria2, AmneziaWG and the subscription headers are untouched. A client picks a new
> value up on its next subscription refresh (`SUBSCRIPTION_UPDATE_INTERVAL_HOURS`). The
> setting is read once at startup — restart **both** `vpn-bot` and `vpn-bot-subscription`
> after changing it.

## AmneziaWG

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `AWG_CONFIG_PATH` | No | `/etc/amnezia/amneziawg/awg0.conf` | Path to the AWG server config file. | `/etc/amnezia/amneziawg/awg0.conf` |
| `AWG_INTERFACE` | No | `awg0` | AWG/WireGuard network interface name. | `awg0` |
| `AWG_NETWORK` | No | `10.0.0.0/24` | IPv4 subnet for the VPN. | `10.0.0.0/24` |
| `AWG_SERVER_ADDRESS` | No | `10.0.0.1` | Server's IPv4 address inside the VPN subnet. | `10.0.0.1` |
| `AWG_ENDPOINT_HOST` | No* | — | Public hostname/IP for AWG endpoint. Required to issue keys. | `vpn.example.com` |
| `AWG_ENDPOINT_PORT` | No* | `0` | Public UDP port for AWG endpoint (0–65535). Issuing an AWG key needs 1–65535, so the default `0` must be replaced first. | `51820` |
| `AWG_SERVER_PUBLIC_KEY` | No | _(empty)_ | AWG server public key (base64). Shown in client configs; control characters are refused. | `ABC123...` |
| `AWG_DNS` | No | `1.1.1.1` | DNS server for AWG clients. | `1.1.1.1` |
| `AWG_MTU` | No | _(auto)_ | MTU for AWG client interface (576–1500). Omit to let client decide. | `1280` |
| `AWG_ALLOWED_IPS` | No | `0.0.0.0/0, ::/0` | Allowed IPs for AWG client routing (full-tunnel by default). | `0.0.0.0/0, ::/0` |
| `AWG_PERSISTENT_KEEPALIVE` | No | `25` | Keepalive interval in seconds (0–86400). | `25` |
| `AWG_USE_PRESHARED_KEY` | No | `true` | Generate and include a preshared key per client. | `true` |
| `AWG_STATS_INTERVAL` | No | `60` | Background traffic stats sampling interval in seconds (0–3600). | `60` |

_Legacy alias: `AWG_CLIENT_DNS` (= `AWG_DNS`)._

## SOCKS5 / Dante

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `SOCKS5_ENABLED` | No | `false` | Enable SOCKS5 proxy backend. | `false` |
| `SOCKS5_HOST` | No* | _(empty)_ | Public host for SOCKS5 (required if `SOCKS5_ENABLED=true`). | `vpn.example.com` |
| `SOCKS5_PORT` | No* | — | Public port for SOCKS5 connections (1–65535). **Required** when `SOCKS5_ENABLED=true` — there is no built-in default; `.env.example` sets `31337`. | `31337` |
| `SOCKS5_LOGIN_PREFIX` | No | `vpn_socks_` | Prefix for all managed Linux users. Must be unique and non-generic. | `vpn_socks_` |
| `SOCKS5_SYSTEM_USER_SHELL` | No | `/usr/sbin/nologin` | Shell for managed SOCKS5 Linux users. | `/usr/sbin/nologin` |
| `SOCKS5_SERVICE_NAME` | No | `danted` | systemd service name for Dante. | `danted` |
| `SOCKS5_PUBLIC_NAME` | No | `SOCKS5 Proxy` | Display name shown in the bot UI. | `SOCKS5 Proxy` |
| `SOCKS5_NOTE` | No | `SOCKS5 Dante proxy on server` | Description shown in proxy access cards. | `SOCKS5 Dante proxy on server` |

## MTProto Proxy

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `MTPROTO_ENABLED` | No | `false` | Enable MTProto proxy backend. | `false` |
| `MTPROTO_MODE` | No | `static` | Proxy mode: `static` (shared secret) or `managed` (per-user secrets). | `static` |
| `MTPROTO_HOST` | No* | _(empty)_ | Public host for MTProto (required if `MTPROTO_ENABLED=true`). | `vpn.example.com` |
| `MTPROTO_PORT` | No | `8443` | Public port for MTProto connections. | `8443` |
| `MTPROTO_SECRET` | No* | _(empty)_ | 🔒 Shared MTProto secret (required if `MTPROTO_MODE=static` and enabled): 32 hex digits. A `dd`-prefixed key, an `ee` fake-TLS secret or their base64 are accepted and normalised (the `dd` prefix is taken off: option 2 adds it back; an `ee` secret gives one link). A value in no known format turns the static links off with a WARNING — the bot starts, the proxy panel shows the format («static secret»), and deploy Phase 1 prints the format, never the secret. | _(hex string)_ |
| `MTPROTO_PUBLIC_NAME` | No | `Telegram MTProto Proxy` | Display name shown in the bot UI. | `Telegram MTProto Proxy` |
| `MTPROTO_NOTE` | No | `MTProto proxy for Telegram` | Description shown in proxy access cards. | `MTProto proxy for Telegram` |
| `MTPROTO_STATS_URL` | No | _(empty)_ | URL for MTProto statistics endpoint. | `http://127.0.0.1:8888/stats` |
| `MTPROTO_SERVICE_NAME` | No | `mtproxy` | systemd service name for MTProxy. | `mtproxy` |
| `MTPROTO_BINARY_PATH` | No | `/usr/local/bin/mtproto-proxy` | Path to the MTProto proxy binary. | `/usr/local/bin/mtproto-proxy` |
| `MTPROTO_RUN_USER` | No | `mtproxy` | User to run the MTProto proxy process as. Never root: an empty value, `root`, `0` or any uid-0 account is replaced by the dedicated `mtproxy` system account (with a WARNING; the deploy creates that account where MTProxy is enabled). | `mtproxy` |
| `MTPROTO_RUN_GROUP` | No | `mtproxy` | Group to run the MTProto proxy process as. Never root: an empty value, `root`, `0` or a gid-0 group becomes `mtproxy`, with a WARNING. | `mtproxy` |
| `MTPROTO_CONFIG_DIR` | No | `/etc/mtproxy` | Directory containing MTProxy base config files. | `/etc/mtproxy` |
| `MTPROTO_PROXY_SECRET_PATH` | No | `/etc/mtproxy/proxy-secret` | Path to the MTProxy `proxy-secret` file. | `/etc/mtproxy/proxy-secret` |
| `MTPROTO_PROXY_MULTI_CONF_PATH` | No | `/etc/mtproxy/proxy-multi.conf` | Path to the MTProxy `proxy-multi.conf` file. | `/etc/mtproxy/proxy-multi.conf` |
| `MTPROTO_MANAGED_DIR` | No | `/etc/mtproxy/vpn-bot` | Directory for bot-managed MTProto files. | `/etc/mtproxy/vpn-bot` |
| `MTPROTO_MANAGED_SECRETS_PATH` | No | `$MTPROTO_MANAGED_DIR/managed-secrets.json` | 🔒 Path to managed secrets JSON. | `/etc/mtproxy/vpn-bot/managed-secrets.json` |
| `MTPROTO_MANAGED_ENV_PATH` | No | `$MTPROTO_MANAGED_DIR/mtproxy.env` | Path to managed MTProxy env file. | `/etc/mtproxy/vpn-bot/mtproxy.env` |
| `MTPROTO_MANAGED_WRAPPER_PATH` | No | `/opt/vpn-service/scripts/run-mtproxy-managed` | Path to the managed-mode wrapper script. | `/opt/vpn-service/scripts/run-mtproxy-managed` |
| `MTPROTO_BACKUP_DIR` | No | `$MTPROTO_MANAGED_DIR/backups` | Directory for MTProto managed-file backups. | `/etc/mtproxy/vpn-bot/backups` |
| `MTPROTO_INTERNAL_STATS_PORT` | No | `8888` | Internal MTProxy stats port (1–65535). | `8888` |
| `MTPROTO_WORKERS` | No | `1` | Number of MTProxy worker processes (1–1024). | `1` |
| `MTPROTO_APPLY_TIMEOUT_SECONDS` | No | `10` | Timeout in seconds for apply + health check (1–3600). | `10` |
| `MTPROTO_ROLLBACK_ON_APPLY_FAILURE` | No | `true` | Automatically restore backup on apply failure. | `true` |
| `MTPROTO_KEEP_LAST_BACKUPS` | No | `10` | Number of managed-file backups to retain (0–1000). | `10` |

## Hysteria2

Hysteria2 runs as a standalone data plane (the `hysteria` server plus the
separate `hy2_auth` endpoint), independent of the bot process. These variables
let the bot build client links and gate issuance. Hysteria2 runs plain QUIC on
UDP/443 (see `deploy/hysteria/config.yaml`) — salamander obfuscation was
dropped; `HYSTERIA2_OBFS_PASSWORD` is deprecated and ignored.

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `HYSTERIA2_ENABLED` | No | `false` | Enable Hysteria2 key issuance in the bot. The data plane runs regardless. | `true` |
| `HYSTERIA2_HOST` | No* | — | Public hostname/IP clients connect to. Required to issue keys. | `vpn.example.com` |
| `HYSTERIA2_PORT` | No | `443` | Public UDP port of the Hysteria2 server (1–65535). Coexists with Xray REALITY on TCP/443. | `443` |
| `HYSTERIA2_SNI` | No* | — | TLS SNI used in the client link. Must match the CN/SAN of the server's cert. Required to issue keys. | `vpn.example.net` |
| `HYSTERIA2_OBFS_PASSWORD` | No | — | **Deprecated** — salamander obfuscation was dropped; the value is parsed (so an existing `.env` doesn't fail startup) but no longer used. 🔒 | _(unset)_ |
| `HYSTERIA2_INSECURE` | No | `false` | Set `insecure=1` in the link (skip TLS cert validation on the client). See below. | `false` |
| `HYSTERIA2_AUTH_LISTEN` | No | `127.0.0.1:8444` | Loopback `host:port` the `hy2_auth` endpoint binds. Host must be loopback. | `127.0.0.1:8444` |
| `HYSTERIA2_STATS_LISTEN` | No | `127.0.0.1:9999` | Loopback `host:port` of the Traffic Stats API. Must match `trafficStats.listen` in `config.yaml`; host must be loopback. | `127.0.0.1:9999` |
| `HYSTERIA2_STATS_SECRET` | No | — | Shared secret for the Traffic Stats API; MUST equal `trafficStats.secret` in `config.yaml`. Empty disables hy2 traffic/online/kick. 🔒 | `s3cret` |
| `HYSTERIA2_STATS_INTERVAL` | No | `60` | Background hy2 traffic-stats sampling interval in seconds (0–3600; 0 disables the loop). | `60` |
| `HYSTERIA2_SERVICE_NAME` | No | `hysteria-server` | systemd unit of the Hysteria2 server, checked by the admin health diagnostics (`systemctl is-active`). | `hysteria-server` |
| `HYSTERIA2_AUTH_SERVICE_NAME` | No | `vpnbot-hy2-auth` | systemd unit of the `hy2_auth` endpoint, checked by the admin health diagnostics; `scripts/deploy.sh` installs `deploy/vpnbot-hy2-auth.service` under this name (while `HYSTERIA2_ENABLED`). | `vpnbot-hy2-auth` |
| `HYSTERIA2_CONFIG_PATH` | No | `/etc/hysteria/config.yaml` | Path to the hysteria-server config, bundled into the offsite recovery archive (when recovery is enabled) so a rebuilt box can restore the data plane. A missing file is skipped. | `/etc/hysteria/config.yaml` |
| `HYSTERIA2_HEALTH_INTERVAL` | No | `60` | How often (seconds) to probe `hy2_auth` `GET /healthz` and reflect it in the dashboard/health **Hysteria2: OK/DEGRADED** entry (0–3600; 0 disables the probe). Only active when `HYSTERIA2_ENABLED`. | `60` |

### Backend health & diagnostics parity

When `HYSTERIA2_ENABLED=true` the bot brings Hysteria2 to parity with Xray/AWG for
operational visibility: the admin **diagnostics** panel runs `systemctl is-active`
on `HYSTERIA2_AUTH_SERVICE_NAME` and `HYSTERIA2_SERVICE_NAME`, and a background
loop polls `hy2_auth` `GET /healthz` every `HYSTERIA2_HEALTH_INTERVAL` seconds to
drive the **Hysteria2: OK/DEGRADED** backend-health entry on the dashboard. This
signal is data-plane liveness only — because Hysteria2 issuance/revocation are
pure `vpn.db` writes with no apply step, a `DEGRADED` mark never blocks issuing or
revoking keys (unlike Xray/AWG, where a degraded backend gates mutations).

> **Note — traffic, online-count and revoke-kick still require the Traffic Stats
> API** (`HYSTERIA2_STATS_SECRET`, below). That data is only obtainable from
> `hysteria-server`'s own Traffic Stats API, which the operator must enable in
> `config.yaml`; the bot cannot synthesise it from any other source. So full
> observability parity is *conditional* on configuring that API.

### Traffic Stats API (`HYSTERIA2_STATS_*`) — traffic, online, revoke-kick

Unlike `hy2_auth` (which only authenticates handshakes), per-key traffic
counters, the online-clients count and immediate session termination on revoke
are served by the Hysteria2 **Traffic Stats API** — a separate authenticated
HTTP server exposed by `hysteria-server` itself. Enable it in
`/etc/hysteria/config.yaml`:

```yaml
trafficStats:
  listen: 127.0.0.1:9999   # must equal HYSTERIA2_STATS_LISTEN (loopback only)
  secret: s3cret           # must equal HYSTERIA2_STATS_SECRET
```

The bot only *reads* it (`GET /traffic`, `GET /online`) and POSTs `/kick` for
whoever is online with a key that was revoked, deleted or has expired, until no
session is left ([how](hysteria.md#an-open-session-after-a-revoke)). Without
`HYSTERIA2_STATS_SECRET` set, hy2 keys show no traffic and no online count, and a
revoke blocks only new handshakes (the live session survives until the client
reconnects) — the pre-Stats-API behaviour. The `id` reported by the API is the
key's stats label (`hy2_<rnd>`), with a suffix once the secret of the key was
changed: the same id `hy2_auth` returns.

### `HYSTERIA2_INSECURE` — off by default (valid cert)

The server presents a valid Let's Encrypt certificate for `HYSTERIA2_SNI`,
issued and renewed by `acme.sh` (DNS-01 through Cloudflare, `dns_cf`) and laid out by the bot —
see [certificate.md](certificate.md) and `deploy/hysteria/config.yaml`. With a real cert there is no need for clients to
skip TLS validation, so `HYSTERIA2_INSECURE` defaults to `false` and
`insecure=1` is not added to issued links at all.

Only flip it to `true` temporarily (e.g. the cert hasn't been provisioned yet
for a fresh domain). While `true`, the client skips TLS certificate validation;
this does not weaken the per-key auth secret, but a blind on-path attacker can
see and probe the handshake, though not decrypt QUIC application data or
authenticate without a valid per-key secret.

## Key Expiry and Trial Access

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `KEY_EXPIRY_CHECK_INTERVAL` | No | `1800` | How often (seconds) to check for expiring/expired keys (0–86400). The same job runs the daily retention: deliveries of broadcasts finished over 90 days ago and relay pairings in a final state over 30 days old are deleted (`services/retention.py`); `0` stops it too. | `1800` |
| `KEY_EXPIRY_NOTIFY_DAYS` | No | _(empty)_ | Comma-separated list of days before expiry to send user notifications (each 1–3650). | `7,3,1` |
| `KEY_EXPIRED_KEEP_DAYS` | No | `30` | An expired key stops working at the next check and stays suspended; it is revoked for good this many days after its term (0–3650, `0` — at once). See [Access limits](access-limits.md). | `30` |
| `KEY_MAX_TRIAL_DAYS` | No | `365` | Maximum duration (days) for trial VPN keys (1–3650). | `30` |

> **Trial access flow.** An approved user without an active key can request a short-lived *trial* key; a superadmin or moderator approves/rejects it from the admin panel, and the granted key is capped at `KEY_MAX_TRIAL_DAYS`. Per-user trial eligibility is tracked (`users.trial_quota_reset_at`) so trials cannot be farmed; the requests live in the `trial_key_requests` table.

## All-in-One Subscription

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `SUBSCRIPTION_ENABLED` | No | `false` | Enable all-in-one subscription bundles: one parent record (`key_bundles`) owning several VPN keys so a single subscription URL carries every protocol at once. While `false` the bundle service refuses every operation **and** the subscription endpoint answers `404` on every request. Switched from the bot: [«🔗 All-in-One»](subscription.md#switching-it-on-and-off-from-the-bot). | `false` |
| `SUBSCRIPTION_BIND_HOST` | No | `127.0.0.1` | Loopback bind host of the standalone subscription endpoint. Plain HTTP — must be a loopback address. | `127.0.0.1` |
| `SUBSCRIPTION_BIND_PORT` | No | `8445` | Loopback bind port of that endpoint. Deliberately not `8443` (already used by `XRAY_XHTTP_PORT` on loopback and `MTPROTO_PORT` publicly). | `8445` |
| `SUBSCRIPTION_PUBLIC_PORT` | No | `0` | Public HTTPS port the same process listens on (aiohttp terminates TLS itself; no reverse proxy in this stack). Empty or `0` disables it. When set, **both** TLS values below are mandatory — without them the process fail-closes and does not start. The deploy opens it in UFW (`scripts/vpn-bot-ufw-apply`, module `subscription`). | `2096` |
| `SUBSCRIPTION_TLS_CERT` | No | *(unset)* | PEM certificate chain served on `SUBSCRIPTION_PUBLIC_PORT`. A group-readable copy of the existing Let's Encrypt material, owned `root:vpn-bot`. | `/etc/vpn-bot/tls/fullchain.pem` |
| `SUBSCRIPTION_TLS_KEY` | No | *(unset)* | PEM private key for that certificate, mode `0640`, group `vpn-bot` — the endpoint reads it as the unprivileged `vpn-bot` user. | `/etc/vpn-bot/tls/privkey.pem` |
| `SUBSCRIPTION_UPDATE_INTERVAL_HOURS` | No | `12` | Value of the `Profile-Update-Interval` response header, in hours (1–168). | `12` |
| `SUBSCRIPTION_RATE_LIMIT_SECONDS` | No | `5` | Throttling window on `GET /sub/{token}`, in seconds; `0` disables throttling (0–3600). | `5` |
| `SUBSCRIPTION_RATE_LIMIT_BURST` | No | `5` | Requests one client may make inside that window before the endpoint answers `429` + `Retry-After` (1–100). The client is the peer **address**, so all devices behind one NAT share a bucket — a burst of `1` makes two phones refreshing at once throttle each other. | `5` |
| `DEVICE_LIMIT_DEFAULT` | No | `0` | How many devices a person may have who has no limit of their own (0–100; `0` = no limit). A place is taken by each device a subscription is on and by each active single key. While there is a limit, an app that sends no HWID gets no subscription. See [devices.md](devices.md). | `3` |
| `SUBSCRIPTION_HUB_MISS_PER_MINUTE` | No | `60` | Requests through a relay are limited per token, so this caps the tokens that resolve to nothing: so many misses per minute through each of them (0–6000; `0` = no budget). Beyond it a token of no active subscription gets `429` instead of a lookup; the subscriptions keep working. Only while `SUBSCRIPTION_RATE_LIMIT_SECONDS` > 0. See [subscription.md](subscription.md#fail-closed-behaviour). | `60` |
| `SUBSCRIPTION_LOCK_PATH` | No | `/run/vpn-bot-subscription/subscription.lock` | Single-instance lock file of the endpoint process (its own, not the bot's). | `/run/vpn-bot-subscription/subscription.lock` |

The endpoint itself is a **separate process** (`python -m subscription_server`,
shipped as `deploy/vpn-bot-subscription.service`) that opens `vpn.db` read-only
and keeps serving while the bot is down — see [docs/subscription.md](subscription.md).

A bundle comes in one of **two kinds**, chosen when it is created and stored in
`key_bundles.kind`. The user cannot change it later; only the superadmin's bulk
reconcile can (see [docs/subscription.md](subscription.md#bringing-existing-bundles-in-line)):

- **basic** — VLESS TCP and Hysteria2;
- **extended** — VLESS TCP, each VLESS XHTTP profile (`base`, `multi`,
  `antisib`) and Hysteria2. Every bundle created before the kind existed is
  `extended`, which is exactly what it was.

Each kind also gets a **copy of every member through each relay** that is enabled
and handed out in subscriptions (basic: +2 keys per relay, extended: +5), grouped by relay, see
[Relay](#relay). The kind also picks how
the subscription names its entries — see
[docs/subscription.md](subscription.md#two-kinds-of-all-in-one).

A bundle provisions **one child key per enabled member** through the same
per-protocol create path a standalone key uses, so children keep the usual
`xray_tcp_*` / `xray_http_*` / `hy2_*` email labels and stay visible to
reconciliation and anomaly detection. AWG is excluded (WireGuard configs do not
ride a base64 v2ray subscription) and so are the SOCKS5/MTProto proxies (a
different entity). Every child of a bundle gets the same `expires_at`, so they
expire together.

**Anomaly alerts about a bundle child name the bundle.** Detection is unchanged —
it still samples per child key by email label — but the alert an admin receives
reports the bundle's id and display label rather than the child's internal label,
which the user has never seen. Children of the **same** bundle crossing the
threshold in one window are rolled up into a **single** alert with their IP
evidence merged, e.g. `bundle #7 · 3 keys affected (VLESS TCP, VLESS HTTP,
HYSTERIA2) · 7 unique networks in the last 60 min`. That is not just noise
reduction: a shared subscription URL lights up several protocols with the same
set of IPs at once, so the collapsed alert states the sharing signal instead of
scattering it across one alert per protocol. Alerts about a standalone key are
unchanged.

Partial-provisioning policy: a protocol switched **off** (its `.env` flag or the
admin protocol-module toggle) is skipped silently and the resulting composition
is recorded in the audit log; a protocol that is **on but degraded** aborts the
whole creation, because a bundle that silently lacks a protocol stays defective
forever while an aborted creation is simply retried.

`SUBSCRIPTION_ENABLED` also gates the **bot UI**: with it `false` the «Create key»
menu offers no all-in-one option, «My keys» lists no bundles, and a
`bundle:*` callback is refused. The subscription URL the bot shows has **no host
variable of its own** — it is `HYSTERIA2_SNI` (falling back to `HYSTERIA2_HOST`)
plus `SUBSCRIPTION_PUBLIC_PORT`, because the endpoint terminates TLS with a copy
of that domain's certificate. With `SUBSCRIPTION_PUBLIC_PORT=0` the endpoint is
loopback-only and the config screen says so instead of showing an unreachable
link. Both processes read `.env` at startup, so flipping the flag needs
`systemctl restart vpn-bot-subscription vpn-bot`.

## Relay

An L4 relay (a VPS that DNATs TCP+UDP/443 to this server) gives users a second
way in. A relay key is an ordinary key on the very same inbounds — its own
uuid/secret/label, the usual `xray_tcp_*` / `xray_http_*` / `hy2_*` prefix — whose
link points at the relay's host instead of the main host. Topology, DNS and the
limitations are in [docs/relay.md](relay.md).

**Relays are managed in the admin panel, not here** (🛡 Админ-панель → 🛰 Relay — one screen; stored in the `relays` table): name, host for links, source IPs, the marker in key names,
on/off, the relay's agent, several relays at once. See
[docs/relay.md](relay.md#managing-relays-in-the-admin-panel). What is handed out through each server, main
included, is «🖥 Серверы» ([servers.md](servers.md)): kept in the database, no `.env` variable.

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `RELAY_HEALTH_INTERVAL` | No | `300` | Seconds between relay health probes (TCP connect + verified TLS handshake to `<relay host>:XRAY_PUBLIC_PORT` with SNI `XRAY_SNI`, for every enabled relay, plus the agent's `status` over SSH for a relay with one); `0` disables the monitor (0–86400). One verdict per relay (🟢 / 🟡 agent / 🔴 traffic): the admins get one message per change, never two. | `300` |
| `HOST_CHECK_INTERVAL` | No | `300` | Seconds between reads of `/var/lib/vpn-bot-host-check/last.json`, the verdict of the host invariants check (`vpn-bot-host-check.timer` 5 min after boot and daily, plus every deploy). The superadmins are alerted when a row turns BEATEN or MISMATCH, when a new LATENT appears, and once when the last BEATEN/MISMATCH is gone — never twice for the same row ([host-state.md](host-state.md#effective-state)); `0` disables the alerts (0–86400). Main server only: a relay runs no bot. | `300` |
| `IP_DRIFT_CHECK_INTERVAL` | No | `600` | Seconds between the checks of the main server's address ([ip-change.md](ip-change.md#the-drift-detector)): the IPv4 on the WAN interface (the device of the default route) and the egress (Cloudflare's `/cdn-cgi/trace`) against the address stored in the database (`schema_meta` `ip_expected_ipv4`). Also checked at startup. A drift alerts every superadmin ONCE per (expected, new) with «🌐 Запустить смену IP»; `0` disables it; otherwise 60–86400 (1–59 is raised to 60 with a WARNING). Main server only. | `600` |
| `SSH_PORT` | No | `54321` | The port ssh listens on, main server and relay ([host-state.md](host-state.md#the-ssh-port)). The deploy renders `ssh.socket`'s `ListenStream=` and an `sshd_config.d` `Port` drop-in from it; a change is a two-phase migration — both ports first (UFW opens the new one), the old one closed only after a proof that the new one works from outside (a connection from outside in the sshd log, «Подтвердить» under the bot's message, on a relay main's probe). No `ALLOW_SSH_CHANGE`. 1–65535, never the TCP port of a service of the role (the deploy refuses it). The bot only reports the migration. | `54321` |
| `SERVER_FLAG_EMOJI` | No | `🇫🇮` | Appended to the display name (`#fragment`) of every standalone key and of basic-subscription members: `<label>_[<relay label>]<flag>`. Display only — the email label never changes. Non-empty, no control characters, at most 16 characters. | `🇫🇮` |
| `RELAY_ENABLED`, `RELAY_NAME`, `RELAY_HOST`, `RELAY_SOURCE_IPS` | No | — | **Obsolete — not read, not even parsed.** Relays live in the `relays` table (an earlier release seeded the relay they described once). A value left here cannot stop the bot; it logs one WARNING at startup and the wizard's self-check shows a yellow `legacy_env` item until the lines are deleted ([relay.md](relay.md#the-obsolete-relay_-in-env)). | — |

**There is no relay port setting.** The relay forwards 1:1, so the port in a relay
link is the protocol's own public port: `XRAY_PUBLIC_PORT` for VLESS (TCP and
every XHTTP profile — they share vless-in's :443), `HYSTERIA2_PORT` for Hysteria2.
Everything else in the link — REALITY `sni`/`pbk`/`sid`/`spx`/`fp`, `flow`, the
XHTTP `path`/`mode`/`extra`, Hysteria2's `sni` — is identical to the direct key's.

**Key names.** Every link's display name is built by one function
(`services.key_naming.key_display_name`):

| Where | Name |
|---|---|
| Standalone key (config screen, QR, create wizard) | `<label>_[<relay label>]<SERVER_FLAG_EMOJI>` — `xray_tcp_ab12c_🇫🇮`, `hy2_x7k2p_🇷🇺➜🇫🇮` (relay label `🇷🇺➜`) |
| Basic subscription | the same as a standalone key; Hysteria2 also ends with `(alt.)` — `hy2_x7k2p_🇫🇮(alt.)`, `hy2_x7k2p_🇷🇺➜🇫🇮(alt.)` |
| Extended subscription | `<label>_[<relay label>]<circle>` — `xray_http_multi_ab12c_🇷🇺➜🟠` (no flag) |

## Announcements

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `SCHEDULED_ANNOUNCEMENTS_INTERVAL` | No | `60` | How often (seconds) the background loop delivers due scheduled announcements (0–86400). `0` disables the loop; announcements can still be scheduled and are delivered after a restart. | `60` |

## Off-site Encrypted Backup

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `OFFSITE_BACKUP_ENCRYPTION_KEY` | No | _(disabled)_ | 🔒 Fernet key of the off-site backup — ONE file per run, the full snapshot `vpnbot_full_*.tar.gz.enc` ([backup-restore.md](backup-restore.md)), sent to every superadmin. Generate with: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Keep it outside the backup (the backup carries `.env`). Leave empty to disable off-site backups. | _(44-char base64url)_ |
| `OFFSITE_BACKUP_INTERVAL` | No | `604800` | Interval (seconds) between off-site backup uploads (0 = disabled). Default is 7 days. | `604800` |
| `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` | No | _(empty)_ | Comma-separated absolute paths (files or directories, walked; symlinks recorded, never followed) **added** to the backup's part that is kept for a rebuild by hand and never restored — host-specific state, e.g. a REALITY decoy site root (`DECOY_ROOT`) kept **outside** `/var/www`. At most 32; `/proc`, `/sys`, `/dev`, `/run` and paths the backup already has are ignored. Read by root's backup run from `.env`. | `/srv/decoy` |

**Deprecated, no longer read** (the old three-file backup of v3.5.1 and earlier is gone): `OFFSITE_BACKUP_INCLUDE_CONFIGS`, `OFFSITE_BACKUP_ENV_PATH`, `OFFSITE_BACKUP_INCLUDE_SYSTEM`, `OFFSITE_BACKUP_SYSTEM_PATHS`, `OFFSITE_BACKUP_SYSTEM_EXCLUDE`, `OFFSITE_BACKUP_SYSTEM_EXCLUDE_EXTRA`, `OFFSITE_BACKUP_INCLUDE_FULL`. Left in `.env`, they change nothing and log one warning at start; remove them when convenient.

## Anomaly Detection

| Variable | Required | Default | Description | Example |
|---|---|---|---|---|
| `ANOMALY_CHECK_INTERVAL` | No | `300` | How often (seconds) to run the anomaly detection scan (0–86400). | `300` |
| `ANOMALY_WINDOW_SECONDS` | No | `3600` | Traffic observation window in seconds (60–86400). | `3600` |
| `ANOMALY_MIN_UNIQUE_IPS` | No | `3` | **Deprecated.** Retained only as the default for `ANOMALY_UNIQUE_NETS`; the detector no longer counts raw IPs (1–1000). | `3` |
| `ANOMALY_UNIQUE_NETS` | No | `ANOMALY_MIN_UNIQUE_IPS` | Alert threshold in **distinct networks** per key within the window (1–1000). Each source IP is normalized to its ASN (via the local iptoasn database at `IP2ASN_DB_PATH`, default `/opt/vpn-service/data/ip2asn-v4.tsv`) or, when the ASN is unknown, to its `/24`. Counting networks instead of raw IPs stops carrier IP rotation and mobile↔Wi-Fi switching for one legitimate user from raising false positives. Keep the database fresh with `deploy/vpn-bot-ip2asn.timer`. | `3` |
| `IP2ASN_DB_PATH` | No | `/opt/vpn-service/data/ip2asn-v4.tsv` | The iptoasn IPv4 table the anomaly detector groups source IPs by (and the fallback country lookups read). Read through settings; `deploy/vpn-bot-ip2asn.timer` writes the file there. A value with control characters falls back to the default with a WARNING — never fatal: without the table the detector groups by `/24`. | `/srv/geo/ip2asn-v4.tsv` |
| `ANOMALY_AUTO_REVOKE` | No | `false` | Automatically revoke flagged keys without admin confirmation. For AWG/Xray (IP-based detection) auto-revoke only takes effect when `ANOMALY_CONCURRENT_WINDOW_SECONDS > 0` — see the note below. | `false` |
| `ANOMALY_COOLDOWN_SECONDS` | No | `7200` | Cooldown before re-flagging the same key (0–86400). | `7200` |
| `ANOMALY_CONCURRENT_WINDOW_SECONDS` | No | `600` | Window for concurrent-connection anomaly detection (0–86400). | `600` |
| `ANOMALY_HYSTERIA2_MAX_CONN` | No | `0` | Flag a Hysteria2 key with >= this many concurrent connections (via the Traffic Stats API `/online`). `0` disables the hy2 check; requires `HYSTERIA2_STATS_SECRET`. | `5` |

> **Relay traffic is IP-blind.** Connections that come in through the relay carry
> the relay's egress address (L4 DNAT, no PROXY protocol), so the source IPs of every
> relay in the admin panel (switched-off ones included, re-read every detection cycle)
> are never recorded — neither the IP nor its network/ASN. The
> inbound is shared, so this takes the IP signal away from **any** key used
> through the relay, direct keys included. Hysteria2's `/online` connection count
> is unaffected. Details: [docs/relay.md](relay.md#limitations).

> **Auto-revoke gating.** Over the full observation window a single roaming/mobile
> user legitimately accumulates many IPs, so revoking on that signal alone would
> hit legitimate users. Therefore, for AWG/Xray, `ANOMALY_AUTO_REVOKE=true` only
> revokes when `ANOMALY_CONCURRENT_WINDOW_SECONDS > 0` (a concurrency signal is
> required); with the concurrent window at `0` the detector is alert-only and logs
> a warning at startup. Hysteria2 uses the inherently concurrent `/online` count,
> so its auto-revoke follows `ANOMALY_AUTO_REVOKE` directly regardless of the
> concurrent-window setting.

## WARP Outbound IP Masking

Operational details are in [`warp.md`](warp.md). Defaults match the provided sudoers
template paths. Changing `WARP_CONFIG_PATH` or `WARP_INTERFACE` requires matching updates
to `/etc/sudoers.d/vpn-bot` and the `vpn-bot-warp-*` helper scripts; mismatches cause silent
sudo failures. Change only if you know what you are doing.

| Variable | Default | Meaning |
| --- | --- | --- |
| `WARP_CONFIG_PATH` | `/etc/amnezia/out-warp.conf` | Installed tunnel config path |
| `WARP_INTERFACE` | `out-warp` | AmneziaWG interface name |
| `WARP_INSTALL_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-install` | Config install helper |
| `WARP_IFACE_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-iface` | Interface up/down helper |
| `WARP_ROUTES_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-routes` | Route add/del helper |
| `WARP_STATUS_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-status` | `awg show` helper |
| `WARP_HELPER_STAGING_DIR` | `/run/vpn-bot/warp` | Private dir for staged uploads |
| `WARP_PING_TARGET` | `162.159.140.245` | ICMP target the health monitor pings to decide tunnel up/down. Default is a Cloudflare anycast address present in typical WARP `AllowedIPs`. Override if your `AllowedIPs` does not cover this address, otherwise the monitor reports false failures. |
| `WARP_MONITOR_OBSERVER_MODE` | `true` | When true (default) the bot's health monitor only **observes** the tunnel (probes, DB state, admin notifications) and never touches the interface or routes — those are owned by systemd (`awg-quick@out-warp` + `warp-routes.service`). Set to `false` only to restore the legacy model where the bot itself brings the interface up/down and adds/removes the routes. |
| `WARP_MONITOR_FAIL_WINDOW_SECONDS` | `60` | Seconds of **continuous** no-response before the monitor declares the tunnel down (and notifies admins). A single answered probe resets the window, so one dropped ICMP probe never raises a false alarm. |
| `WARP_MONITOR_RECOVER_WINDOW_SECONDS` | `60` | Seconds of **continuous** success before the monitor declares the tunnel recovered. A single failed probe resets the window. |
| `WARP_MONITOR_INTERVAL_SECONDS` | `10` | Probe interval during normal operation. |
| `WARP_MONITOR_FAST_INTERVAL_SECONDS` | `3` | Faster probe interval used the moment a probe gets no response, so an outage (and the start of recovery) is detected quickly. |
| `WARP_SPLIT_LIST_PATH` | `/etc/vpn-bot/warp-split.list` | Path to the selective-split prefix list. The bot reads this file directly (0644); writes go exclusively via `WARP_SPLIT_APPLY_HELPER_PATH`. Change only if you relocate the file — update the sudoers grant to match. |
| `WARP_SPLIT_APPLY_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-split-apply` | Privileged helper that validates, atomically writes the split list, and restarts `vpn-bot-warp-split`. Must be root:root 0755 with a `NOPASSWD` sudoers grant. |
| `WARP_SPLIT_STATE_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-split-state` | Privileged on/off/restart/status helper for the split **routing** (table T). The On/Off/Restart buttons call it to retract/re-apply the per-prefix `dev out-warp` routes and write the disabled marker — it never touches `awg-quick@out-warp`. Must be root:root 0755 with pinned-verb `NOPASSWD` grants. |
| `WARP_SPLIT_DISABLED_MARKER_PATH` | `/etc/vpn-bot/warp-split.disabled` | Root-owned (0644) marker recording the "off" intent. When present, `vpn-bot-warp-split` reconciles table T to empty on every boot-apply, so an "off" state survives reboot. The bot reads it directly; only the state helper writes it. |
| `WARP_PROXY_EGRESS_ENABLED` | `false` | Route LOCAL proxy egress (Dante/Xray/MTProto) through the WARP tunnel too. When `true` the Xray config writer binds the freedom outbound's egress source to the tunnel IP (`sendThrough` = the config's `[Interface] Address`) so its traffic is diverted into the tunnel by `vpn-bot-warp-routes`. Off by default; flip on only as part of the manual [WARP proxy egress](warp.md#warp-proxy-egress-masking-the-proxies-outbound-ip) activation runbook. Legacy alias: `WARP_PROXY_EGRESS`. |
| `WARP_SPLIT_FEEDS_INTERVAL_SEC` | `0` | Seconds between automatic prefix-feed refreshes. **`0` (the default) disables the scheduler entirely** — the feed subsystem then only runs when an admin presses "Refresh now". Set e.g. `21600` (6 h) to enable. See [prefix feeds](warp.md#prefix-feeds-automatic-list-updates). |
| `WARP_SPLIT_FEED_TIMEOUT_SEC` | `20` | Total HTTP timeout for one feed download (5–300). A timeout is a fetch failure: the last good cached body is used and the routed list does not change. |
| `WARP_SPLIT_FEED_MAX_BYTES` | `2000000` | Size cap for a feed body. Enforced from `Content-Length` when present and again while streaming, so a broken or hostile endpoint cannot make the bot buffer an unbounded response. |
| `WARP_SPLIT_FEED_CACHE_DIR` | `/var/lib/vpn-bot/warp-feeds` | Where the last successfully parsed body of each feed is cached (dir 0700, files 0600). This cache is what makes a failed refresh harmless — without it a dead upstream would shorten the routed list. |
| `WARP_SPLIT_FEEDS_MODE` | `review` | What a scheduled run may **do**, as opposed to how often it runs: `off` (applies nothing), `review` (every change — including one that passes every threshold — goes to the admins as a card and is applied only by hand), `auto` (applies what clears the guards below, queues the rest). `off` disables applying at any interval; interval `0` disables the run at any mode. See [supervised refresh](warp.md#supervised-refresh-review-and-auto). |
| `WARP_SPLIT_MAX_SHRINK_PCT` | `20` | A source that loses more than this share of its **address** coverage (versus the last state actually applied) is held for approval. Applies to subtract sources too, where the direction is mirrored: a shrinking subtrahend carves out less, so *more* foreign address space enters the tunnel. |
| `WARP_SPLIT_MAX_GROWTH_PCT` | `50` | Growth of the merged list's **address** coverage, versus the last applied state, above which the change is held for approval. Values above 100 are legitimate (enabling a second feed can more than double the list). |
| `WARP_SPLIT_CONFIRM_STREAK` | `2` | `auto` only: how many consecutive runs must compute the *same* candidate before it is applied, so one broken publication corrected an hour later never reaches the routing table. Pure re-aggregation (identical coverage, different prefix count) is exempt. |
| `WARP_SPLIT_FEED_STALE_AFTER_SEC` | `259200` | A source whose last successful fetch is older than this makes the merged state "incomplete": the candidate is queued for approval rather than applied from a copy nobody has been able to confirm. Default is 3 days. |
| `WARP_SPLIT_ALERT_COOLDOWN_SEC` | `3600` | Minimum gap between two identical alerts about the same source. The ledger is held **in memory**, so a bot restart can repeat one message; approval cards are never suppressed by it. |
| `WARP_SPLIT_FEED_FAIL_STREAK` | `3` | Consecutive failed fetches of one source before the admins are told. One timeout is noise — the merge falls back to the cache; three runs in a row is a feed that has stopped. |
| `WARP_SPLIT_MAX_PREFIXES` | `1500` | Hard ceiling on the merged list. Exceeding it refuses the **whole** operation and alerts — never a partial apply. Relevant because subtraction fragments prefixes (`goog − cloud` turns 99 prefixes into 262). |
| `WARP_SPLIT_MIN_PREFIXLEN` | `8` | Shortest prefix allowed in the list. Anything broader (`/7`, `0.0.0.0/0`, …) is refused: it is far more likely a typo than intent, and it would route a large share of the internet through the tunnel. |

## Legacy / Compatibility

| Variable | Required | Default | Description |
|---|---|---|---|
| `DEFAULT_PROXY_TYPE` | No | _(empty)_ | Legacy proxy entry type (internal use only; does not drive user-facing proxy flow). |
| `DEFAULT_PROXY_HOST` | No | _(empty)_ | Legacy proxy host. |
| `DEFAULT_PROXY_PORT` | No | _(empty)_ | Legacy proxy port. |
| `DEFAULT_PROXY_LOGIN` | No | _(empty)_ | Legacy proxy login. |
| `DEFAULT_PROXY_PASSWORD` | No | _(empty)_ | 🔒 Legacy proxy password. |
| `DEFAULT_PROXY_NOTE` | No | _(empty)_ | Legacy proxy note. |

## Notes

- If `XRAY_INBOUND_TAG` is empty, the adapter uses the first inbound with `settings.clients`.
- If `XRAY_MANAGE_SHORT_IDS=false`, `XRAY_SHORT_ID` must be set.
- `XRAY_APPLY_MODE=api` is the default apply mode (root deployment; adds/removes keys in the running Xray, so nobody else's connection breaks, with [a few exceptions](deployment.md#open-connections-when-a-key-changes)). Use `restart`/`reload` only in the non-root privilege-helper model — the helper ignores `api`/`reload` and always restarts Xray.
- `XRAY_APPLY_MODE=api` is incompatible with `PRIVILEGE_HELPERS_ENABLED=true`. When privilege helpers are enabled the bot applies Xray config changes through the `vpn-bot-xray-apply` sudo helper, which always calls `systemctl restart xray` regardless of `XRAY_APPLY_MODE`. Use `restart` mode with privilege helpers; `reload` and `api` modes are not honoured by the helper. See [Deployment → Xray API Mode](deployment.md#xray-api-mode).
- `SQLITE_SYNCHRONOUS=FULL` is the safer default for this control-plane database. `NORMAL` is faster but can lose the last committed transactions on OS or power failure while VPN backend state has already changed.
- `AWG_CLIENT_DNS` is supported only as a legacy alias; use `AWG_DNS` for new deployments.
- `AWG_ENDPOINT_HOST` and `AWG_ENDPOINT_PORT` should point to the public AWG endpoint clients will use.
- `SOCKS5_ENABLED=true` requires `SOCKS5_HOST`, `SOCKS5_PORT`, and a safe `SOCKS5_LOGIN_PREFIX`. Dante must already be installed and listening; the bot only creates/locks/deletes managed Linux users with that prefix.
- `MTPROTO_ENABLED=true` requires `MTPROTO_HOST`. `MTPROTO_MODE=static` also requires `MTPROTO_SECRET`.
- `MTPROTO_MODE=static` is compatibility mode: the bot shows a shared MTProto secret and can only deactivate a user's SQLite record. True per-user server-side revoke is impossible in static mode without rotating the shared secret.
- `MTPROTO_MODE=managed` creates one unique secret per user. See [Proxy backends → MTProto managed mode](proxy.md) for the full operational model.
- `MTPROTO_SECRET`, SOCKS5 passwords, and real production endpoints with credentials must never be committed. `.env.example` intentionally keeps proxy secrets empty.
- `DEFAULT_PROXY_*` is legacy compatibility storage and does not drive the new user-facing proxy access flow.
