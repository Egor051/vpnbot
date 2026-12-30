# Proxy Backends (SOCKS5 / MTProto)

The bot does not install Dante or MTProxy. Prepare them on the VDS first, then enable the
relevant env flags (see [Configuration](configuration.md)).

## SOCKS5 / Dante

- Dante listens on the configured public host/port, for example `0.0.0.0:31337`.
- Authentication is Linux username/password.
- The bot process does not call account-management tools directly in production. It uses `sudo -n /usr/local/sbin/vpn-bot-socks5-user ...`; the helper is the only code allowed to call `getent`, `useradd`, `chpasswd`, `passwd -l`, and `userdel`.
- The bot refuses to manage Linux users whose login does not start with `SOCKS5_LOGIN_PREFIX`.
- **The daemon config is yours, but for one block.** In `/etc/danted.conf` the deploy keeps only the
  rules between two markers ([closed networks](#closed-networks)). The rest is yours: the listener
  port, `external:`, rules of your own. The shape of the file with placeholders is
  `deploy/danted.conf.example`; the [protocol installer of the bot](protocol-install.md) writes the
  file from it too. When you set it up yourself, fill the placeholders into a copy; do **not** `cp` it.
  Leave `socksmethod: username` as it is: the users the bot creates depend on it. The `internal:` port must match `SOCKS5_PORT` in
  `.env`, and `external:` is the WARP proxy-egress switch — see
  [WARP → WARP proxy egress](warp.md#warp-proxy-egress-masking-the-proxies-outbound-ip) and
  `deploy/danted-warp.conf` before changing it.

### Closed networks

A SOCKS5 client goes out to the internet, but reaches neither the server itself nor a private network
behind it. Those are the `socks block` rules between the markers `# >>> vpn-bot: closed networks` and
`# <<< vpn-bot: closed networks`: one for every IPv4 network of the
[common list](hysteria.md#closed-networks-acl).

- **Who keeps it.** The deploy: it takes the block from `deploy/danted.conf.example`, checks the result
  with `danted -V` and restarts danted if it was running. There is nothing to do by hand. The next
  deploy replaces whatever was edited between the markers.
- **The place.** Into a file without markers the block goes before the first `socks pass`. After that its
  place stays: a rule of yours may stand above it. Danted acts on the first rule that matches, so **a
  block moved below the general `socks pass` closes nothing**. The deploy does not notice that.
- **When the block does not go in.** The file has no `socks pass`, the markers are damaged, or `danted -V`
  refuses the file. Most often the `external:` address is not on the server now: the WARP tunnel is down.
  The deploy prints a warning with the reason, leaves the file and danted alone and goes on. The next
  deploy puts the block in by itself; until then the daily [host check](host-state.md) names the difference.
- **`command:` in the rules is not optional.** Without it a rule also takes the replies to a client whose
  own address is private, and that client loses UDP.
- **The rules do not close the server's public address** — why, and what to do about it:
  [hysteria.md](hysteria.md#closed-networks-acl).

## Through an internal relay

With an internal relay (in Russia) SOCKS5 can be handed out through it **always**, not only while
main is cut off: «🛰 Relay» → «🛡 Отказоустойчивость» → «⚙️ Дополнительно» → «🧦 SOCKS5 через relay» (off by default,
[failover.md](failover.md)).

- **The address** in the links is a DNS name (`px.<zone>`), not an IP. When the relay dies or changes,
  the bot moves the name and the links stay the same.
- **The order.** The port is added on the external relays and the internal one, the relay reaches it,
  the DNS record is created and the public resolvers show it — and only then do the links change. Any
  failure leaves them as they were.
- **The announcement.** One message with the new link, only after «📣 Разослать пользователям с прокси новую ссылку».
- **Switched off**, the links carry `SOCKS5_HOST` again and the name points at the main server, so
  the links handed out keep working.
- MTProto is not handed out through a relay.

## While main is cut off from Russia

Main's address is dead at the border then, and a proxy handed out as `SOCKS5_HOST:SOCKS5_PORT` is dead for
users in Russia. When the DNS names are at the [spare server](failover.md#the-spare-server):

- **The address.** The «Прокси» section and everything the bot hands out for SOCKS5 and MTProto
  (`Host`/`Port`, `socks5://`, `https://t.me/socks?…`, `https://t.me/proxy?…`, the stats) is rendered
  with **the spare's IPv4**, the port unchanged; the names back at main — `SOCKS5_HOST` / `MTPROTO_HOST`
  again. One source: `ProxyEndpoints.endpoint()` in services/proxy_endpoint.py. Logins, passwords and
  secrets stay. Details: [failover.md → The proxies' address](failover.md#the-proxies-address).
- **The forward.** While the failover is on, every relay abroad forwards `SOCKS5_PORT` (and `MTPROTO_PORT`
  when that module is on) all the time, as an optional port: a stopped danted is a warning there, never a
  dead relay. The bot keeps it so by itself. Do **not** switch the SOCKS5 module off and on to «kick» it: that
  deletes every SOCKS5 access.
- **The card.** The SOCKS5 card ends with a tap-to-add link «➕ Добавить прокси в Telegram»
  (`https://t.me/socks?…`) — not a «Telegram:» value, which read as a key of its own. With MTProto off
  nothing of it is shown in «Прокси» or sent in the broadcast.
- **TCP CONNECT only.** UDP ASSOCIATE does not work through a relay (danted hands out its own address
  for UDP); Telegram needs TCP only.
- **danted** sees every such connection from the relay's IP: `client pass` / `socks pass` must let it in
  (the template has `from: 0.0.0.0/0`); a fail2ban of your own on danted — the relays in `ignoreip`.
- **Saved links** do not move by themselves: after a switch — optionally — «📣 Разослать пользователям
  с прокси новую ссылку» on the DNS names' screen.

## MTProto static mode

- Set `MTPROTO_MODE=static` and provide `MTPROTO_SECRET`.
- MTProxy is managed outside the bot by its own systemd unit.
- The bot does not edit MTProxy files in static mode.
- User output always includes both Telegram links: plain secret first, then the `dd` random-padding variant.
- Static mode uses a shared secret; blocking one user only deactivates the bot record and does not revoke that user server-side.

## MTProto managed mode

- Set `MTPROTO_MODE=managed`; do not set a shared production secret in `MTPROTO_SECRET` for new users.
- MTProxy must already be installed and have valid `proxy-secret` and `proxy-multi.conf` files.
- Install the managed wrapper/drop-in once during deploy. The default model is the
  **root-wrapper** model: the wrapper runs as root. systemd starts the wrapper as root, the
  wrapper reads root-only managed env/secrets, and it starts `mtproto-proxy` with `-u mtproxy`
  from `MTPROTO_RUN_USER` so the proxy process drops privileges internally. The proxy binds its
  port as root before it drops them, so a port below 1024 needs no extra capability. The
  account is never root: an empty `MTPROTO_RUN_USER`, `root` or any uid-0 account makes both
  the bot (settings, with a WARNING) and the wrapper (with a warning in the journal) use the
  dedicated `mtproxy` system account instead, and the wrapper refuses to start the proxy if
  that account is missing or uid 0. `scripts/deploy.sh` creates `mtproxy` (`useradd --system`)
  where MTProxy is enabled and the account is missing, and Phase 1 prints which account the
  proxy will run as.
  ```bash
  # /opt/vpn-service/scripts is the checkout's own (root-owned) scripts/ directory:
  # install the wrapper into it, do not re-create it with another mode.
  sudo install -m 700 -o root -g root deploy/run-mtproxy-managed /opt/vpn-service/scripts/run-mtproxy-managed
  sudo install -m 700 -d /etc/systemd/system/mtproxy.service.d
  sudo install -m 600 deploy/mtproxy-vpn-bot-managed.conf /etc/systemd/system/mtproxy.service.d/vpn-bot-managed.conf
  sudo install -m 700 -d /etc/mtproxy/vpn-bot /etc/mtproxy/vpn-bot/backups
  sudo chown root:root /etc/mtproxy/vpn-bot /etc/mtproxy/vpn-bot/backups
  sudo /opt/vpn-service/.venv/bin/python - <<'PY'
  import json, secrets
  from pathlib import Path
  managed = Path("/etc/mtproxy/vpn-bot")
  placeholder = secrets.token_hex(16)
  (managed / "managed-secrets.json").write_text(json.dumps({
      "version": 1,
      "generation": 0,
      "managed_by": "vpn-bot",
      "secrets": [],
      "runtime_secrets": [{"secret": placeholder, "fingerprint": "empty-placeholder", "purpose": "empty-placeholder"}],
  }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
  (managed / "mtproxy.env").write_text(
      "MTPROTO_BINARY_PATH=/usr/local/bin/mtproto-proxy\n"
      "MTPROTO_RUN_USER=mtproxy\n"
      "MTPROTO_RUN_GROUP=mtproxy\n"
      "MTPROTO_PROXY_SECRET_PATH=/etc/mtproxy/proxy-secret\n"
      "MTPROTO_PROXY_MULTI_CONF_PATH=/etc/mtproxy/proxy-multi.conf\n"
      "MTPROTO_MANAGED_SECRETS_PATH=/etc/mtproxy/vpn-bot/managed-secrets.json\n"
      "MTPROTO_PORT=8443\n"
      "MTPROTO_INTERNAL_STATS_PORT=8888\n"
      "MTPROTO_WORKERS=1\n",
      encoding="utf-8",
  )
  PY
  sudo chmod 600 /etc/mtproxy/vpn-bot/managed-secrets.json /etc/mtproxy/vpn-bot/mtproxy.env
  sudo chown root:root /etc/mtproxy/vpn-bot/managed-secrets.json /etc/mtproxy/vpn-bot/mtproxy.env
  sudo systemctl daemon-reload
  sudo systemctl restart mtproxy
  sudo systemctl status mtproxy --no-pager
  sudo ss -tlnp | grep 8443
  ```
  This snippet is the root model: the bot itself runs as root and reads the root-only
  files. With the non-root bot and `PRIVILEGE_HELPERS_ENABLED=true`, the bot must read
  `managed-secrets.json` and `mtproxy.env`, so run `deploy/setup-nonroot-helper-mode.sh` **after**
  the snippet (or run it again): it sets `/etc/mtproxy/vpn-bot` to root:vpn-bot `0750` and the
  two files to root:vpn-bot `0640` — the modes the apply helper itself writes. Re-running the
  snippet afterwards puts them back to root-only, and bot issue/revoke fails.
- The drop-in clears any existing `User=`/`Group=` from `mtproxy.service`; `systemctl show mtproxy -p User -p Group -p ExecStart` should show empty `User`/`Group` and `ExecStart=/opt/vpn-service/scripts/run-mtproxy-managed`.
- If `MTPROTO_MANAGED_WRAPPER_PATH` or `MTPROTO_MANAGED_ENV_PATH` differs from the defaults, edit the installed wrapper/drop-in during deploy and run `systemctl daemon-reload` manually.
- The installed wrapper is a copy of `deploy/run-mtproxy-managed` (not a symlink; a gitignored install artifact, so `git pull`/`git reset` leave it alone). `scripts/deploy.sh` keeps it current: it is an `OUT_OF_REPO_HELPERS` entry (`absent-ok`, mode `0700`), so once managed mode is set up on the host every deploy that changes `deploy/run-mtproxy-managed` installs it atomically, restarts `mtproxy` when it was running (a restart that fails rolls the deploy back) and puts the old copy back on a rollback. A host without managed mode gets nothing.
- Before switching `MTPROTO_MODE=managed` on, confirm `MTPROTO_MANAGED_SECRETS_PATH` in the live `mtproxy.env` points at the directory that actually holds `managed-secrets.json`. The managed directory is `/etc/mtproxy/vpn-bot/` (hyphenated — matching the repo default and `MTPROTO_MANAGED_ENV_PATH`); a legacy non-hyphen path such as `/etc/mtproxy/vpnbot/managed-secrets.json` will not be found and the wrapper will fail to read secrets. Reconcile the spelling on both the env variable and the on-disk file first.
- Do not set `MTPROTO_MODE=managed` in `vpn-bot` until the placeholder managed baseline above has restarted successfully and `mtproxy` is active/listening. Bot issue/revoke refuses to proceed when `MTPROTO_MANAGED_SECRETS_PATH` or `MTPROTO_MANAGED_ENV_PATH` is missing, so the first helper apply always has known-good files to roll back to.
- At runtime the non-root bot stages MTProxy candidates under `/run/vpn-bot/mtproxy`. The `/usr/local/sbin/vpn-bot-mtproxy-apply` helper validates the staged files, writes `managed-secrets.json` and `mtproxy.env`, restarts `mtproxy`, checks `systemctl is-active`, checks that `MTPROTO_PORT` is listening, and restores the previous managed files on apply failure.
- The helper has fixed targets, not the bot's settings: the files in `/etc/mtproxy/vpn-bot/` and the `mtproxy` unit. In helper mode keep `MTPROTO_MANAGED_SECRETS_PATH` and `MTPROTO_MANAGED_ENV_PATH` at their defaults under `/etc/mtproxy/vpn-bot/`, and the service named `mtproxy`.
- Backups differ by mode. The root bot (no helpers) copies the managed files to `MTPROTO_BACKUP_DIR/<backup-id>/` (default `/etc/mtproxy/vpn-bot/backups`) and keeps the last `MTPROTO_KEEP_LAST_BACKUPS`. The helper writes `<name>.<time_ns>.bak` next to each file in `/etc/mtproxy/vpn-bot/` (for example `managed-secrets.json.1764000000000000000.bak`) and keeps the newest 10 of each; it does not use `MTPROTO_BACKUP_DIR`.
- Normal issue/revoke does not write `/etc/systemd/system` and does not run `systemctl daemon-reload`; install or update the MTProxy unit/drop-in manually during deploy.
- Managed mode gives real per-user revoke by removing only that user's secret from the active MTProxy list. Other users' secrets remain in the managed file.
- Raw MTProto secrets are not shown in admin status, audit, logs, README, or `.env.example`; admin diagnostics use counts and fingerprints only.
- Root model: managed secrets and env files are root:root `0600`; backup directories are root:root `0700`; backup files that may contain secrets are root:root `0600`. Helper mode: the managed directory is root:vpn-bot `0750`, and the managed files and the helper's `.bak` copies (they hold the same secrets) are root:vpn-bot `0640`. In both: the wrapper is root:root `0700`; the systemd drop-in contains no secrets and can be root:root `0600`.

### MTProto managed mode visibility checks

- `systemctl cat mtproxy` and `systemctl show mtproxy -p User -p Group -p ExecStart -p Environment` should show only the wrapper/env paths, not raw secrets. In the default root-wrapper model, `User` and `Group` are empty at service level.
- `journalctl -u vpn-bot` and `journalctl -u mtproxy` should not contain raw MTProto secrets; the bot redacts audit/error details and the wrapper does not print secrets. If your MTProxy build logs accepted secrets or generated links, do not use managed mode until that logging is disabled or the binary is replaced.
- The official `mtproto-proxy` binary accepts client secrets as `-S <secret>` arguments. That means raw secrets can be visible in process argv to root, and to unprivileged users unless `/proc` is hardened. Restrict shell access, mount `/proc` with `hidepid=2` (`scripts/vpn-bot-host-check` shows a `WARN proc hidepid` row while MTProto is on and `/proc` lacks it), and do not enable managed mode with this binary if your requirement is "raw MTProto secrets are never visible to root-level process inspection".

### Manual rollback for managed MTProto

1. Stop `vpn-bot`.
2. Find the latest known-good backup: in the root model under `MTPROTO_BACKUP_DIR`, default `/etc/mtproxy/vpn-bot/backups`; in helper mode the `<name>.<time_ns>.bak` files in `/etc/mtproxy/vpn-bot/` (the largest number is the newest).
3. Restore the previous managed secrets/env files from it if automatic rollback did not recover, keeping the owner and mode of the file you replace (`sudo install -m 640 -o root -g vpn-bot <backup> <target>` in helper mode).
4. Run `sudo systemctl restart mtproxy`.
5. Check `sudo systemctl status mtproxy --no-pager` and `sudo ss -tlnp | grep 8443`.

## Proxy statistics

Proxy statistics are lifecycle/accounting stats from SQLite: issued, active,
revoked/deactivated, timestamps, status, reason, and error. The bot does not invent per-user
traffic for Dante or MTProxy. Without Dante per-login accounting or a safe aggregate MTProxy
stats endpoint, traffic is shown as unavailable.
