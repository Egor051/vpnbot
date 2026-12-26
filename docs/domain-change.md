# Changing the server's domain

The domain the server is known by may have to move — the move `old.example.net` →
`vpn.example.net` was made by hand once (vless-selfsteal d1–d3). **🧙 Setup wizard → 🌐 Domain
change** makes it repeatable: two runs of the wizard's `domain` mode, each a plan with the diff,
apply → verify → rollback, behind TOTP. Between them is the **grace**: the old and the new names
both work, so links and subscriptions imported with the old name keep working while their users
move.

🇷🇺 Russian version: [domain-change.ru.md](domain-change.ru.md)

## What depends on the domain

Measured in the code for this mode (step 0 of the PR):

| Where | What | Who changes it |
|---|---|---|
| the certificate | the SAN of the bot's acme.sh domain (vpn-bot-cert, [certificate.md](certificate.md)); hysteria (its `sniGuard` is `dns-san` by default: an SNI outside the SAN is refused), nginx's self-steal vhost and the subscription endpoint read it | the root helper → `vpn-bot-cert issue` |
| REALITY | `inbounds[*].streamSettings.realitySettings.serverNames` in Xray's `config.json` — a REALITY client whose SNI is not in it is handed to the decoy | the root helper (under the bot's `ConfigFileLock`, `xray run -test`, restart) |
| nginx | `server_name` of the vhost on `127.0.0.1:8443` (the self-steal target and the Hysteria2 masquerade); `vpn-bot-site` takes its first name as the site's domain. Several `server_name` lines are one list to nginx, and the change writes them as one | the root helper (`nginx -t`, reload) |
| `.env` | `XRAY_SNI` (alias `XRAY_SERVER_NAME`), `HYSTERIA2_SNI` — the SNI of every link; **the subscription's host is `HYSTERIA2_SNI`** (`bot/bundles.py`), not a setting of its own; `XRAY_PUBLIC_HOST` / `HYSTERIA2_HOST` when they are names under the old domain (an IPv4 is left alone) | the root helper (a backup first; the bot and the subscription endpoint restart after a green verify) |
| the bot's A records | `dns_records` (W1): a record of a name under the old domain gets a twin under the new one (same purpose; the relays' origin keeps `fallback_origin` and becomes the new one), `proxied=false`, TTL 60 | the bot |
| the failover set | `failover_names`: a name under the old domain gets its twin in the set (its A record → main) — the set is not ownership, the old name's record is never deleted | the bot |
| links on a name | `failover_direct_host` (W4) under the old domain → its twin | the bot |
| relays | an agent's forward to a name under the old domain → its twin (`apply target=`; a relay abroad never to a name of the failover set — to the origin); `RELAY_CHECK_SNI` — the SNI `vpn-relay-apply check` verifies main's certificate with — through the agent's new `check-sni` (agent 6) | the bot |
| shown, not changed | a relay without an agent, a relay's own host under the old domain (its A record is not the bot's), standalone keys whose links carry the old SNI (counted) | — |

The SSH port and UFW are never touched.

**What the code allows** (and the prompt did not say): the old and the new domain may be in the
**same or in two different Cloudflare zones of the bot's token** (e.g. `example.org` →
`example.net`, both in its account): the grace's ONE certificate carries names of both zones, and
vpn-bot-cert validates each name in its own zone — acme.sh's `dns_cf` takes one `CF_Zone_ID` for
all names, so names in several zones go through the helper's own DNS hook with every zone's id
pinned ([certificate.md](certificate.md#names-in-several-zones)); the token must **edit** both
zones, checked before the plan. A move from another DNS **provider** (duckdns → Cloudflare, the
move this repeats) cannot validate the old names with this token and is refused at once. And the
REALITY serverNames of the grace would have stopped every deploy: Phase 1's backend-config-sync
compared the list's length with the skeleton's one placeholder — it now takes a list of names
there, and `install-xray` keeps the list while `XRAY_SNI` is in it
([backend-config-sync.md](backend-config-sync.md)).

## «➕ Add the new domain» — the grace (`stage=add`)

The screen works out the old domain (the certificate's name) and the zones, as the bot's token
sees them: `zone` — the typed new domain's, `old_zone` — the old domain's when it is another one
(then the token's check of [certificate.md](certificate.md) runs on **both** zones: visible,
readable, a TXT probe written and deleted in each — DNS-01 of the old and the new names, the new
names' A records). Refused at once: the same name, one under the other, an old domain in no zone of
the token (another DNS provider), a token that cannot edit one of the zones, no certificate of the
bot, no token, a grace already running.

* **plan** — the root helper: the certificate's names before → after (each old name gets its
  twin; the certificate's own name stays — a reissue; `*.<new domain>` is always added, and names
  under it are not asked for one by one), every REALITY inbound's serverNames, the
  vhost's `server_name` (the new names first; of several vhosts on `127.0.0.1:8443` only the site's,
  [site.md](site.md#several-vhosts-on-that-address) — another one with a name under the old domain is
  left alone and named in a warning), the `.env` keys; the bot's part through the wizard's
  `ask` (`plan`): the A records, the failover set's twins, the direct links' name, each relay;
  warnings (a relay without an agent or with an agent older than `check-sni`). Refused: the
  DNS names at the spare server, a new name that points at another address, a name that cannot be read.
* **apply**, in this order — the bot's A records first (`ask dns`: a relay's new forward target
  and DoH need them), the certificate (`vpn-bot-cert issue`, DNS-01, with the trial issue: up to 3300 s; it changes no
  network, so it comes **before** the dead-man), then a **dead-man** (`systemd-run
  --on-active=2400`), Xray's serverNames (under both of the bot's `ConfigFileLock` files: its
  next whole-file rewrite reads them), nginx, `.env`, and the bot's relays and names (`ask apply`).
  Every change is journaled before it is made.
* **verify** — `vpn-bot-cert status` (the SAN covers every new and old name, every reader holds
  the new pair), Xray active with the planned serverNames, nginx's `server_name`, a TLS handshake
  on `127.0.0.1:8443` with SNI = the new names **and** the old ones (verified against the system's
  roots — loopback only), `.env`; then from outside (`ask verify`): DoH sees the new names, and a
  relay's agent with the new `RELAY_CHECK_SNI` passes its verified TLS handshake to main. Green:
  the dead-man disarmed, `vpn-bot-subscription` and the bot restart to read `.env`.
* **rollback** — the journal backwards: `.env` and the vhost from their backups, serverNames as
  they were (Xray restarted), the certificate's backup restored and every reader acted on again
  (`vpn-bot-cert act`); the bot puts its own writes back (an after-finish hook): the records it
  created deleted, the failover twins removed, the relays re-pointed.

After a success the grace starts (`schema_meta` `domain_change`: old, new, zone, `old_zone` when
the old domain is in another zone, since); «🏁 Finish» runs with the same zones. New
links and the subscriptions (on their next refresh) carry the new name; links imported before
keep the old one — and it keeps working.

## The counter — who still comes with the old name

The screen shows, per day since the grace began (the last 7):

* **XHTTP** — Xray's connections with an old / a new SNI. Xray writes a REALITY client's SNI in
  exactly one place: `realName = <sni>` in its error log, at loglevel `info`, on the VLESS
  inbound's fallback path — the XHTTP-over-REALITY clients. `/var/log/xray` is `nobody`'s 0700,
  so a read-only root helper counts it: `vpn-bot-domain-stats --json` (sudo, the exact grant),
  the live log and its newest rotated copy, by the log's own day.
* **subscriptions** — how many distinct subscriptions were fetched through an old / a new
  host. A subscription URL keeps the host it was imported with. The endpoint records the token's
  fingerprint (12 hex of SHA-256, never the token) per day and `Host` in
  `/run/vpn-bot-subscription/hosts.json` (its RuntimeDirectory, written atomically at most once a
  minute).
* **standalone keys** (direct and relay — a relay key carries main's SNI) issued before the
  grace: their links carry the old SNI until re-imported. **«📣 Send «update your key»»** (TOTP)
  tells their owners — one message per owner, a button per key.

The bot keeps what it saw (`domain_sni_counts`: the largest count per day and name;
`domain_sub_hosts`: the union of fingerprints per day and host), hourly during the grace and when
the screen opens, so a rotated log or a restarted endpoint loses nothing it already read.

**What it cannot see**: a VLESS-Vision client's SNI is logged nowhere (the access log carries the
user and the destination, never the SNI; REALITY's `show` prints no SNI for a client that
authenticated), and Hysteria2 logs `client connected` with the address and the user — no SNI.
The screen says so. With Xray's loglevel below `info` there are no `realName` lines at all — the
screen says that too.

## «🏁 Finish» — the old names go (`stage=finish`)

A **separate confirmation** first: the counter of the last 3 days, the standalone keys with the
old SNI, and what goes — then TOTP, then the run's own plan and «✅ Применить».

* **plan** — only the names under the old domain, never a new one: the certificate without them, with `*.<new domain>`
  (its own name renamed to its twin when it was an old one: `vpn-bot-cert issue --rename-from`, a
  new acme.sh domain; the old one is released and moved aside, so acme.sh stops renewing it),
  serverNames and `server_name` without them; the bot: the A records it owns under the old domain
  (deleted at Cloudflare — an adopted one only loses its ownership), the failover set's old names,
  a relay still on the old SNI. Refused: `.env` still on the old domain (add first), a name with
  no twin, the direct links or a relay still on an old name, the DNS names at the spare server.
* **apply** — the certificate, the dead-man, Xray, nginx, the bot. **verify** — the SAN without
  the old names, the TLS handshake with the new ones, a relay's check. **rollback** — the
  certificate (the new acme.sh domain aside, the old one back, the backup restored, `act`),
  nginx, Xray; the bot re-creates the records it deleted and puts the old names back in the set.

After a success the old names stop working: keys with the old SNI at once, subscriptions fetched
through the old host stop refreshing (their last links already carry the new SNI and keep
working).

## Where it lives

| What | Where |
|---|---|
| the mode's root helper | `scripts/wizard/vpn-bot-wizard-domain` → `/usr/local/sbin/vpn-bot-wizard-domain` (`OUT_OF_REPO_HELPERS`, required on main; `INSTALL_HELPERS`) |
| the counter's root helper | `scripts/vpn-bot-domain-stats` → `/usr/local/sbin/vpn-bot-domain-stats` (the same; sudoers `VPN_BOT_DOMAIN_STATS`: exactly `--json`) |
| the bot's part | `services/domain_change.py`, the screen `bot/handlers/admin_domain.py`, `bot/domain_views.py` |
| the subscriptions' hosts | `subscription_server/hosts.py` → `/run/vpn-bot-subscription/hosts.json` |
| the relay's SNI | agent 6: `check-sni sni=<name>`, `check_sni` in `status` ([relay.md](relay.md)) |
| state | `schema_meta`: `domain_change`, `domain_plan`, `domain_journal`, `domain_sni_counts`, `domain_sub_hosts` — no schema change |

TOTP actions: `wizard_domain` (a run and its «✅ Применить»), `domain_finish`, `domain_notice`.
Audit: the wizard's rows, `domain_dns_applied`, `domain_applied`, `domain_verified`,
`domain_add_succeeded`, `domain_finish_succeeded`, `domain_rolled_back`, `domain_notice_sent`,
`relay_agent_check_sni`.
