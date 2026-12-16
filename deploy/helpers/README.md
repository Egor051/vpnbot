# Privileged Helpers

> ⚠️ **Note:** These helpers are for the **non-root privilege-separated deployment model** (`User=vpn-bot` + `PRIVILEGE_HELPERS_ENABLED=true`). If you are running the **root+api mode** (`User=root` + `XRAY_APPLY_MODE=api`), helpers are not used and this README does not apply. See [Deployment → Xray API Mode](../../docs/deployment.md#xray-api-mode).

The non-root deployment runs `vpn-bot.service` as `User=vpn-bot` and `Group=vpn-bot`. Privileged backend mutation is restricted to fixed sudo helper entrypoints installed under `/usr/local/sbin`; the application checkout copy is source material only.

Install helpers and sudoers as root:

```bash
install -o root -g root -m 0755 deploy/helpers/vpn-bot-socks5-user /usr/local/sbin/vpn-bot-socks5-user
install -o root -g root -m 0755 deploy/helpers/vpn-bot-xray-apply /usr/local/sbin/vpn-bot-xray-apply
install -o root -g root -m 0755 deploy/helpers/vpn-bot-awg-apply /usr/local/sbin/vpn-bot-awg-apply
install -o root -g root -m 0755 deploy/helpers/vpn-bot-mtproxy-apply /usr/local/sbin/vpn-bot-mtproxy-apply
install -o root -g root -m 0755 deploy/helpers/vpn-bot-protocol-uninstall /usr/local/sbin/vpn-bot-protocol-uninstall
visudo -cf deploy/sudoers.d/vpn-bot.example
install -o root -g root -m 0440 deploy/sudoers.d/vpn-bot.example /etc/sudoers.d/.vpn-bot.new
visudo -cf /etc/sudoers.d/.vpn-bot.new && mv -f /etc/sudoers.d/.vpn-bot.new /etc/sudoers.d/vpn-bot
```

The sudoers file is never written in place: a truncated or invalid `/etc/sudoers.d/vpn-bot`
makes `sudo` refuse every user, the operator included. The copy is checked under a name
with a dot, which sudo ignores in `sudoers.d`, and only then renamed over the live file.
`deploy/setup-nonroot-helper-mode.sh` installs it the same way and finds the repo files
from its own location, so it can be run from any directory.

Expected ownership and modes:

- Helpers: `root:root` `0755`.
- Sudoers: `/etc/sudoers.d/vpn-bot` `root:root` `0440`.
- Code, deploy files, and `.venv`: not writable by `vpn-bot`.
- Runtime state writable by `vpn-bot`: `/opt/vpn-service/data`, `/opt/vpn-service/logs` if file logs are enabled, and `/run/vpn-bot`.

## Helper Mode Settings

Production helper mode uses:

```env
PRIVILEGE_HELPERS_ENABLED=true
HELPER_STAGING_ROOT=/run/vpn-bot
SOCKS5_USER_HELPER_PATH=/usr/local/sbin/vpn-bot-socks5-user
XRAY_APPLY_HELPER_PATH=/usr/local/sbin/vpn-bot-xray-apply
AWG_APPLY_HELPER_PATH=/usr/local/sbin/vpn-bot-awg-apply
MTPROTO_APPLY_HELPER_PATH=/usr/local/sbin/vpn-bot-mtproxy-apply
XRAY_HELPER_STAGING_DIR=/run/vpn-bot/xray
AWG_HELPER_STAGING_DIR=/run/vpn-bot/awg
MTPROTO_HELPER_STAGING_DIR=/run/vpn-bot/mtproxy
```

The Python adapters call helpers through `sudo -n`, pass arguments as argv lists, and stage sensitive config files under the helper staging directories with private modes. The helpers validate staged paths again and reject symlinks, relative paths, and paths outside their fixed staging roots.

Helpers are not a generic root shell. Sudoers grants no raw account-management, service-manager, file-copy, Xray, AWG/WG, or MTProxy binaries. Each helper accepts only its fixed backend target and validates all actions, paths, prefixes, and staged file contents before touching root-owned state.

## Interfaces

Protocol uninstall (both models — in the root model the bot runs the checkout copy
directly; see [docs/protocol-uninstall.md](../../docs/protocol-uninstall.md)):

- `vpn-bot-protocol-uninstall plan <xray|awg|socks5|mtproto|hysteria2>` — JSON plan, read-only
- `vpn-bot-protocol-uninstall apply <proto> <sha256>` — backup, removal by the compiled-in manifest, rollback on error

The bot passes no path: every unit, path, port, package and user comes from the manifest in the helper, and the names `.env` may override are read and validated by the helper itself.

SOCKS5:

- `vpn-bot-socks5-user exists <login>`
- `vpn-bot-socks5-user create <login>`
- `vpn-bot-socks5-user set-password <login>` with the password read from stdin
- `vpn-bot-socks5-user lock <login>`
- `vpn-bot-socks5-user delete <login>`

The SOCKS5 helper enforces `vpn_socks_` and `^[A-Za-z_][A-Za-z0-9_]{0,31}$`, uses `/usr/sbin/nologin`, never accepts password material in argv, and must never print passwords.

Xray:

- `vpn-bot-xray-apply apply <candidate_config_path>`
- `vpn-bot-xray-apply validate <candidate_config_path>`
- `vpn-bot-xray-apply status`

Candidates must live under `/run/vpn-bot/xray`. The helper validates JSON, runs `/usr/local/bin/xray run -test -config <candidate>`, installs `/usr/local/etc/xray/config.json` atomically as `nobody:vpn-bot` mode `0640` (world-unreadable; group-readable for non-root reads), restarts fixed service `xray`, verifies active state, and restores the previous config on failure. Each `apply` first copies the live config to `config.json.<time_ns>.bak`; after a successful apply the helper keeps the newest 10 of those ([Backup retention](#backup-retention)).

AWG:

- `vpn-bot-awg-apply apply <candidate_config_path>`
- `vpn-bot-awg-apply validate <candidate_config_path>`
- `vpn-bot-awg-apply status`
- `vpn-bot-awg-apply show-peers`
- `vpn-bot-awg-apply show-transfer`

Candidates must live under `/run/vpn-bot/awg`. The helper refuses (exit `64`) any candidate line outside its per-section key allowlist, read the way awg-quick reads keys (case-insensitive, comment and surrounding whitespace ignored): `[Interface]` may carry only `PrivateKey`, `Address`, `ListenPort`, `DNS`, `MTU`, `Jc`/`Jmin`/`Jmax`, `S1`–`S4`, `H1`–`H4`, `I1`–`I5` and the hook keys below; `[Peer]` only `PublicKey`, `PresharedKey` and `AllowedIPs` — what `deploy/awg/awg0.conf.example` and the bot's peer blocks hold. Text before the first section, a header other than `[Interface]`/`[Peer]`, a second `[Interface]`, a line without `=` and any other key (`FwMark`, `Table`, `Endpoint`, …) are refused before anything runs. `vpn-bot-awg-apply check-live` (root only, not in sudoers) applies the same allowlist to the live `awg0.conf`: the bot carries its `[Interface]` and every peer it did not write into each candidate, so a live key outside the list would make every apply fail. It also refuses a candidate whose `[Interface]` `PreUp`/`PostUp`/`PreDown`/`PostDown`/`SaveConfig` lines differ from those of the live `awg0.conf` — parsed the way awg-quick parses them (case-insensitive, comments and whitespace ignored); with no live config none are allowed, and a NUL byte is refused. awg-quick runs those hooks as root on every start of `awg-quick@awg0`; the bot copies the operator-owned `[Interface]` verbatim, so its candidates always repeat the live hooks, and a hook is changed only by the operator editing `awg0.conf` on the host. The helper then validates with `awg-quick strip` or `wg-quick strip`, installs `/etc/amnezia/amneziawg/awg0.conf` atomically as `root:vpn-bot` mode `0640` (world-unreadable; group-readable for non-root reads — note this exposes the server WireGuard PrivateKey to the `vpn-bot` group, an accepted trade-off), applies runtime with fixed-interface `syncconf` for `awg0`, checks `awg-quick@awg0`, and restores the previous config on failure. Each `apply` first copies the live config to `awg0.conf.<time_ns>.bak` — one more copy of the `[Interface] PrivateKey` — and after a successful apply the helper keeps the newest 10 of those ([Backup retention](#backup-retention)).

MTProxy:

- `vpn-bot-mtproxy-apply apply <candidate_dir>`
- `vpn-bot-mtproxy-apply status`

The candidate directory must live under `/run/vpn-bot/mtproxy` and contain `managed-secrets.json` plus `mtproxy.env`. The helper validates managed-secrets JSON shape without printing secrets, and checks every `mtproxy.env` value by the rules `deploy/run-mtproxy-managed` applies before it builds the proxy's argv (binary allowlist, absolute paths, ASCII ports `1..65535`, `MTPROTO_WORKERS` `1..1024`, `MTPROTO_RUN_USER`/`MTPROTO_RUN_GROUP` plain names and never `root` or uid/gid 0, no control characters) — a value the wrapper would refuse is refused here (exit `64`) before anything is installed; installs `/etc/mtproxy/vpn-bot/managed-secrets.json` and `/etc/mtproxy/vpn-bot/mtproxy.env` atomically as `root:vpn-bot` mode `0640` in a `0750` `root:vpn-bot` directory (world-unreadable; group-readable for non-root reads), restarts fixed service `mtproxy`, verifies active state and the configured port, and restores previous files on failure. Each `apply` first copies both live files to `<name>.<time_ns>.bak`; after a successful apply the helper keeps the newest 10 of each ([Backup retention](#backup-retention)).

These `root:vpn-bot 0640` modes are for the **non-root helper deployment**: they let the unprivileged bot read managed status, and the managed-mode wrapper (which always runs as root — see [Proxy → MTProto managed mode](../../docs/proxy.md)) reads them regardless. The **root+direct manual install** documented in `docs/proxy.md` instead uses `root:root 0600`. Both are correct because the wrapper runs as root and drops the proxy to `MTPROTO_RUN_USER` via `-u`; they are not a contradiction.

## The interpreter

The Python helpers start with `#!/usr/bin/python3 -I`: the system interpreter in isolated mode,
like the root scripts in `scripts/`. It ignores `PYTHONPATH`, `PYTHONSTARTUP` and the other
`PYTHON*` variables, the user site directory and the current directory, so a root helper never
loads code from the caller's environment, even where a sudoers file drops `env_reset`.

## How an apply helper reads the candidate

`vpn-bot-xray-apply`, `vpn-bot-awg-apply` and `vpn-bot-mtproxy-apply` treat the staging tree as hostile: it belongs to the bot, which can rewrite or swap a file at any moment. So:

- **One read.** The candidate is opened **once**, every path component below the staging root with `O_NOFOLLOW` (a directory swapped for a symlink after validation is refused), `O_NONBLOCK` (a FIFO swapped in fails instead of blocking the root process), and only a regular file of at most 16 MiB (4 MiB per MTProxy file) is read. Every later step — JSON/env checks, `xray run -test`, `awg-quick strip`, the install itself — works on a root-private `0600` copy written next to the live file (`.<name>.<time_ns>.candidate…`, removed when the helper exits). What is validated is byte for byte what is installed.
- **One apply at a time.** An apply takes a root-only `flock` (`.<name>.helper.lock` next to the live config; `.helper.lock` in `/etc/mtproxy/vpn-bot`) and waits up to 60 s for a previous apply. The bot gives up on a helper after its own timeout but cannot kill it (it runs as root), so without the lock its next apply could interleave with a rollback still in progress. A wait that runs out exits `70` with `another … apply is still running`.
- **Every command is bounded.** `systemctl`, `xray`, `awg`/`wg`, `awg-quick`/`wg-quick`, `ss`, `useradd`/`chpasswd`/`userdel` run with a timeout (30 s; 10 s for status queries). A command that times out fails the step with `<command> timed out after <n>s` (exit `70`) and an apply rolls back as for any other failure. `vpn-bot-socks5-user set-password` reads at most 1024 characters of password from stdin.
- **`awg-quick strip` gets `awg0.conf`.** awg-quick/wg-quick refuse a config path whose last segment is not an interface name followed by `.conf`, so the strip input is written as `awg0.conf` inside a private `mkdtemp` directory in `/etc/amnezia/amneziawg` (removed right after). The previous `.awg0.conf.<time_ns>.strip` name was refused, so every helper apply of an AWG config failed.

## Backup retention

`vpn-bot-xray-apply`, `vpn-bot-awg-apply` and `vpn-bot-mtproxy-apply` copy every file they are about to replace to `<name>.<time_ns>.bak` next to it, so a failed apply can be rolled back. Before this, nothing ever deleted those copies. Now each helper prunes its **own** copies itself:

- **How many:** the newest **10** per target file — `config.json`, `awg0.conf`, and `managed-secrets.json` and `mtproxy.env` each on their own. The number is a constant in the helper (`BACKUP_KEEP`), not a setting: the helpers run through sudo with a fixed argv and do not read `.env`. It equals the default of `XRAY_CONFIG_BACKUP_KEEP`, which bounds the copies the bot writes itself in the root+api model. "Newest" is the `time_ns` in the name, not the mtime (a copy carries the mtime of the config it copied). The copy the current apply just wrote is never deleted.
- **What:** only regular files whose **whole** name is `<name>.<19 digits>.bak` — the shape `time.time_ns()` has had since 2001. Never touched: a symlink or a directory with such a name, the bot's own `<name>.<stamp>.<ns>.<token>.bak` (root+api model), and an operator's copy such as `config.json.pre-migration.bak`, `config.json.$(date +%s).bak` (10 digits) or `config.json.20261116.bak`.
- **When:** only after an `apply` that succeeded. A failed apply prunes nothing — its copy is the config that was just restored, and stays as evidence, whether or not the rollback worked. `validate` and `status` prune nothing (`validate` writes only the temporary copy described above).
- **On error:** a pruning failure prints `warning: … not pruned: <reason>` to stderr and the exit code stays `0`, because the apply itself succeeded. The bot ignores a helper's stderr when it exits `0`, so you only see that warning when you run the helper by hand.

The deploy refreshes these helpers too (see the registry note below): an installed copy picks this up with the next `scripts/redeploy.sh`, and the first successful apply after that removes all but the newest 10 copies that have built up.

## WARP outbound-IP masking helpers

The WARP module ships four additional sudo helpers (in `scripts/`, installed to
`/usr/local/sbin`). Unlike the backend helpers above, the WARP helpers are
**always** invoked via `sudo` regardless of `PRIVILEGE_HELPERS_ENABLED` (the
module manages a dedicated `out-warp` AmneziaWG interface and its routes so that
selected apps' traffic leaves from the tunnel endpoint, masking the server's
outbound IP; the bot itself stays unprivileged). The module is disabled by
default and does nothing until an admin uploads a config and enables it.

```bash
install -o root -g root -m 0755 scripts/vpn-bot-warp-install /usr/local/sbin/vpn-bot-warp-install
install -o root -g root -m 0755 scripts/vpn-bot-warp-iface   /usr/local/sbin/vpn-bot-warp-iface
install -o root -g root -m 0755 scripts/vpn-bot-warp-routes  /usr/local/sbin/vpn-bot-warp-routes
install -o root -g root -m 0755 scripts/vpn-bot-warp-status  /usr/local/sbin/vpn-bot-warp-status
```

`scripts/deploy.sh` now refreshes these WARP helpers itself in Phase 2
(`install_out_of_repo_helpers`): after it advances the tree to `origin/main` it
reinstalls any helper whose installed `/usr/local/sbin` copy differs from the
checkout, and — because `warp-routes.service` *executes*
`vpn-bot-warp-routes` — it runs `systemctl daemon-reload && systemctl restart
warp-routes.service` whenever that helper changed and the unit was active before
the deploy. So a normal `sudo bash scripts/redeploy.sh` keeps `/usr/local/sbin`
in sync automatically; you no longer install these by hand after a deploy.

> **Why this step exists (the drift it closes).** The helpers' tracked source
> lives in the checkout, but the installed copy lives out-of-repo under
> `/usr/local/sbin`. `git reset --hard` advances the source and **never** the
> installed copy, so before this step a `git reset` left the stale
> `/usr/local/sbin/vpn-bot-warp-routes` in place — which is exactly how the broken
> routing helper kept running after the source was fixed, taking
> `warp-routes.service` down. Phase 2 now closes that drift structurally; the
> `PHASE1_ONLY=1` / `CHECK=1` report lists any helper drift it *would* refresh, as
> information only (there is no `ALLOW_*` override for it — it is not a gate).
> `deploy/setup-nonroot-helper-mode.sh` also still installs (and refreshes) these
> four helpers, for first-time setup and for hosts provisioned outside the deploy
> script; the `install` commands above remain the manual equivalent.
>
> The restart runs the helper's counter self-check (#242). On an idle client the
> data-plane probe **skips** (an idle tunnel is not a broken one) and the helper
> still exits `0`, so a skipped probe never fails the deploy; only a genuine
> routing failure (non-zero exit) does, and that triggers the normal rollback.

### The split layer + `warp-failsafe`: refreshed, never re-applied

`deploy/setup-nonroot-helper-mode.sh` installs four more `scripts/` helpers to
`/usr/local/sbin` on top of the full-tunnel base: `vpn-bot-warp-split`,
`vpn-bot-warp-split-state`, `vpn-bot-warp-split-apply` and `warp-failsafe`. They
carry `OUT_OF_REPO_HELPERS` entries too, so Phase 2 closes their drift exactly
like the four above.

They were **missing** from that array until this change, and the consequence is
the reason the registry is now CI-enforced: on 2026-08-01, PR #274 changed
`scripts/vpn-bot-warp-split`, the deploy succeeded and printed *"out-of-repo
helpers already matched the checkout (no drift to close)"*, and the installed copy
never moved. The gate was blind to those files while reporting green — worse than
having no gate. `tests/test_deploy_helper_registry_guard.py` now fails when any
`scripts/` file is installed to `/usr/local/sbin` without an entry.

That check reads the `scripts/` listing, so it can only ask about names that exist
there — a unit executing `/usr/local/sbin/<name>` with no `scripts/<name>` file is
filtered out of its evidence and it reports green, which is the same shape of
blindness one level up. A second scan therefore runs from the **install site**
instead: every `/usr/local/sbin` path a shipped `deploy/*.service` or
`deploy/*.timer` executes (`ExecStart=`, `ExecStop=`, and the rest of the `Exec*=`
family) and every one a `deploy/sudoers.d/*` fragment grants must be registered, or
carry an explicit justified exemption in `EXEC_SBIN_EXEMPTIONS`. The sudoers source
is not decorative: `vpn-bot-warp-split-state` and `vpn-bot-warp-split-apply` are
executed by no unit at all, so units alone would cover only one of the three split
helpers the incident was about. The `deploy/helpers/` backends used to be the standing
exemption, refreshed only by rerunning `deploy/setup-nonroot-helper-mode.sh`; they are
`OUT_OF_REPO_HELPERS` entries now too (`absent-ok`: a host without the helper-nonroot mode
gets none of them), so every deploy keeps an installed copy current and a rollback puts the
old one back. `deploy/setup-nonroot-helper-mode.sh` still installs them the first time.

Unlike `warp-routes` and `vpnbot-hy2-warp-mark`, these four are **refreshed on
disk but never re-applied by the deploy**, and that asymmetry is deliberate:

* The split ON/OFF state belongs to the **operator**, carried by the root-owned
  marker `/etc/vpn-bot/warp-split.disabled` and the saved `warp-split.list` —
  neither of which lives in git. Restarting `vpn-bot-warp-split.service` would
  reconcile table T on the deploy's schedule instead of the operator's; the
  `vpn-bot-warp-split-state on|off|restart` verbs are the sanctioned way to move
  it. This is the same operator-intent policy the two re-applied units already
  follow (both are gated on a was-active pre-state so a deploy never re-activates
  what an operator took down) — for the split layer the intent signal is the
  marker, so honouring it means touching nothing.
* `warp-failsafe` is a boot watchdog that sleeps `WARP_FAILSAFE_DELAY` (~75s) and
  then tears WARP routing down if the **host's own** egress ended up inside the
  tunnel. Re-running it mid-deploy would burn that sleep in the deploy's critical
  path and could revert live WARP routing on a healthy host.

Both take effect on the next boot / next operator action, which is exactly when
their input is meaningful.

### `vpnbot-hy2-warp-mark` — Hysteria2 egress → WARP, port from `HYSTERIA2_PORT`

`vpnbot-hy2-warp-mark` marks locally-generated Hysteria2 packets (owner-uid) into
the WARP policy table so hy2 egress obeys the same split as the rest of WARP. It
was hand-maintained on the box; it is now a **tracked** helper
(`scripts/vpnbot-hy2-warp-mark`) and is **self-installed** by the same Phase 2
step as the WARP helpers — its `OUT_OF_REPO_HELPERS` entry closes any drift
between the checkout and `/usr/local/sbin/vpnbot-hy2-warp-mark` on every deploy.

The one difference from the WARP helpers is how it is re-applied. The `--sport`
RETURN exemption is **derived from `HYSTERIA2_PORT`** (the single source of truth
the bot reads too) instead of a hardcoded port — resolved from the bot `.env`
(override with `HY2_ENV`) and range-checked **before** the first `iptables` touch,
so a missing / non-numeric / out-of-range value fails closed (exit `3`) without
applying a rule built on a bad port. Because the port lives in `.env` (not git), a
port change leaves the helper file byte-identical, so the "helper changed" trigger
would miss it. Phase 2 therefore **re-applies `vpnbot-hy2-warp-mark.service`
whenever it was active pre-deploy** — not only when the file changed — so the
exemption always follows the current `HYSTERIA2_PORT`. The oneshot is idempotent,
so on an unchanged port this re-apply is a no-op.

**The unit file itself is tracked too** — `deploy/vpnbot-hy2-warp-mark.service`. It
used to exist only on the host: the helper was registered and refreshed, the unit
was listed in `deploy/managed-units.list` and re-applied by Phase 2, but there was
no file in `deploy/` to compare it against, so the unit-drift scan had nothing to
report and a rebuilt host had nothing to restore. Now `deploy.sh` installs and refreshes it
(`MANAGED_HOST_FILES`, `gate=HYSTERIA2;when=/usr/local/sbin/vpnbot-hy2-warp-mark`): once the
helper is on the host and Hysteria2 is on, the unit file follows the repo, and a changed
file is restarted when it was active. Enabling it the first time is the opt-in:

```bash
sudo systemctl enable --now vpnbot-hy2-warp-mark
```

One intended difference from the copy that may already be installed: the tracked
file orders itself after **`vpn-bot-warp-split.service`**, while a host provisioned
before the rename still says `vpnbot-warp-split.service` — a unit
`deploy/setup-nonroot-helper-mode.sh` *removes*, so that ordering edge is silently
dead there. The unit's own header explains it. The legacy **`vpnbot-`** prefix in the
unit and helper names is deliberate and stays.

### Ownership model: systemd owns the interface and routes; the bot only observes

The `out-warp` interface and its policy routes have **one** owner: **systemd**.
The interface is brought up by the stock `awg-quick@out-warp.service`; the policy
rules, the dynamic routing table's default route (table number read at runtime from
`awg show out-warp fwmark`, never hardcoded) and per-daemon marks by
`warp-routes.service`. The
bot's WARP health monitor runs in **observer mode** (the default,
`WARP_MONITOR_OBSERVER_MODE=true`): it pings the tunnel, records state in the DB
and notifies admins, but it **never** runs `awg-quick`, `ip route` or `ip rule`.

This is deliberate. Previously both `warp-routes.service` (at boot) and the bot's
monitor managed the same `ip rule`/`ip route` entries; a flaky probe in the bot
would tear down routes that the service had installed, producing a
recovered → add → fail → del → down flap every ~30–60 s. With a single owner the
flapping is gone, and the WARP toggle in the admin panel now starts/stops **only**
the observer monitor — toggling it off no longer drops the tunnel or wipes the
routes.

`awg-quick up out-warp` resolves the interface name to
`/etc/amnezia/amneziawg/out-warp.conf`, whereas the install helper writes the
canonical config to `/etc/amnezia/out-warp.conf`. Do **not** duplicate the file —
point the name awg-quick expects at the canonical one with a symlink, so there is
still a single source of truth (and the bot's pinned sudoers paths stay valid):

Installing `warp-routes.service` is the opt-in to WARP: from then on every deploy keeps it,
the reassert units, `warp-failsafe.service`, `vpn-bot-warp-split.service` and the MTProxy
ordering drop-in current (`MANAGED_HOST_FILES`, `when=/etc/systemd/system/warp-routes.service`).

```bash
install -o root -g root -m 0644 deploy/warp-routes.service /etc/systemd/system/warp-routes.service
systemctl daemon-reload

# 1. Let awg-quick@out-warp find the installed config by interface name.
mkdir -p /etc/amnezia/amneziawg
ln -sf /etc/amnezia/out-warp.conf /etc/amnezia/amneziawg/out-warp.conf

# 2. Bring the interface up via systemd (NOT the bot).
systemctl enable --now awg-quick@out-warp

# 3. Install the policy routing. warp-routes.service is bound to the interface unit
#    (Requires=/After=/PartOf=awg-quick@out-warp.service) so routes land only after
#    the interface is up and are re-applied whenever it restarts.
systemctl enable --now warp-routes.service
```

To restore the legacy model where the bot manages the interface and routes itself
(not recommended — it reintroduces the two-owner flapping), set
`WARP_MONITOR_OBSERVER_MODE=false` and leave the systemd units disabled.

Interfaces:

- `vpn-bot-warp-install install <staged_config>` — validates the AmneziaWG format
  (`[Interface]`/`[Peer]`, `Jc`/`S1`/`S2`, non-empty `AllowedIPs`), **rejects**
  `PreUp`/`PostUp`/`PreDown`/`PostDown` hooks (awg-quick would run them as root),
  validates every `AllowedIPs` token as a real CIDR, strips `DNS`, forces
  `Table = auto` and adds `PersistentKeepalive = 25`, writes
  `/etc/amnezia/out-warp.conf` (mode `0600`) and `/etc/amnezia/out-warp-routes.list`
  (one CIDR per line from `AllowedIPs`, which is never modified — kept for the
  admin-panel route count), and points `/etc/amnezia/amneziawg/out-warp.conf` at
  the canonical config via a symlink so `awg-quick@out-warp` resolves it by name.
  `Table = auto` is mandatory: it makes awg-quick set an fwmark on the WG socket
  (loop protection) and create the dynamic routing table the routes helper diverts
  the client subnet into; the previous `Table = off` is what caused the routing
  loop. The source must be a non-symlink file inside the staging dir; the bot
  stages the upload under `/run/vpn-bot/warp/warp-upload-*.conf`.
- `vpn-bot-warp-install remove` — deletes `/etc/amnezia/out-warp.conf`,
  `/etc/amnezia/out-warp-routes.list` and the
  `/etc/amnezia/amneziawg/out-warp.conf` symlink from disk. Called by
  `delete_config` to ensure the PrivateKey does not persist after config removal.
- `vpn-bot-warp-iface {up|down} /etc/amnezia/out-warp.conf` — runs
  `awg-quick up|down` (AmneziaWG, **not** `wg-quick`).
- `vpn-bot-warp-routes {add|del} out-warp` — installs the production-proven policy
  routing that diverts the **AmneziaWG client subnet** (`10.0.0.0/24`) through the
  tunnel while the host itself stays on the direct path. The tunnel is brought up
  by `awg-quick@out-warp` with `Table = auto`, which creates a **dynamic** routing
  table (the first free number from 51820 up, equal to the WG-socket fwmark) with
  a default route via `out-warp`, plus the host-bypass rules
  `not fwmark <T> table <T>` and `table main suppress_prefixlength 0` that would
  otherwise tunnel the whole box. `add` therefore: (1) reads the table number from
  `awg show out-warp fwmark` (never hardcoded); (2) **strips the host-bypass
  immediately** so SSH/the bot keep egressing directly — the critical safety step;
  (3) installs a single narrow rule `from 10.0.0.0/24 lookup <T>` (priority 1000);
  (4) pins the WARP endpoint (read from `awg show`) to the real WAN gateway in
  **both** the main and the tunnel table (anti-loop); (5) swaps the NAT — drops any
  direct `MASQUERADE -s 10.0.0.0/24 -o <wan>` and adds `MASQUERADE -o out-warp`;
  (6) inserts the `FORWARD` accepts **above UFW** (`-I FORWARD 1`, `awg0`↔`out-warp`,
  since UFW's FORWARD policy is DROP); (7) sets `rp_filter=2`. It then self-checks
  and rolls back to direct client egress on failure. The self-check confirms the
  **host** is NOT in the tunnel (host route + `warp=off` curl trace) and the client
  routing is installed (rule + tunnel-table default), then **observes the tunnel's
  byte counters** to confirm real client egress. It deliberately never simulates the
  client path with `ip route get`: that mark is set from **conntrack**, which the
  stateless `ip route get` cannot reproduce, so it would report false negatives. A
  quiet tunnel (no live client) skips the data-plane check rather than failing.
  Every add step is idempotent. `del`
  reverses everything, restores the direct WAN `MASQUERADE` for the client subnet
  and is safe on a clean system; it never restores the host-bypass (the host must
  always stay direct). The table number and endpoint are always resolved at
  runtime. Forwarding **Dante/Xray/MTProto** through WARP is out of scope here —
  this helper diverts AmneziaWG clients only.
- `vpn-bot-warp-status out-warp` — runs `awg show out-warp`.

`awg-quick`/`awg` (AmneziaWG userspace tools) must be installed at
`/usr/bin/awg-quick` and `/usr/bin/awg`; the module blocks startup with a clear
admin-panel error when the binary is missing.

### Prerequisites

Before enabling the WARP module, verify that the `ping` binary has the
`cap_net_raw` file capability (required by `ping -I <iface>`):

```bash
getcap $(which ping)
# Expected output contains: cap_net_raw=ep
# e.g. /usr/bin/ping cap_net_raw=ep
```

If the capability is missing, the health monitor's probes will silently fail on
startup and the routes will be pulled down immediately. To add the capability:

```bash
sudo setcap cap_net_raw+ep $(which ping)
```

On most modern distros `ping` ships with this capability set. If yours does not,
add the `setcap` call to your server provisioning script.

## Rollout Checks

1. Install helpers and `/etc/sudoers.d/vpn-bot` with the ownership and modes above.
2. Validate sudoers with `visudo -cf /etc/sudoers.d/vpn-bot`.
3. Set `PRIVILEGE_HELPERS_ENABLED=true` and `BOT_LOCK_PATH=/run/vpn-bot/vpn-bot.lock`.
4. Install `deploy/vpn-bot.nonroot.example.service` as the active non-root unit. (The shipped `deploy/vpn-bot.service` is the root+api default; if you install from it instead, edit it to the non-root profile — `User=vpn-bot`, `Group=vpn-bot`, `ProtectSystem=strict`, `ReadWritePaths` — first.)
5. Run `python deploy/check-nonroot-helper-mode.py` before and after restarting the service.
6. Run a staged issue/revoke test for Xray, AWG, SOCKS5, and managed MTProxy.

Emergency rollback from non-root mode is to restore the backed-up pre-cutover unit and matching `.env`, disable `PRIVILEGE_HELPERS_ENABLED`, and restart `vpn-bot`.
