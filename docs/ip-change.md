# Changing the main server's IP address

The hoster may move the main server to another IPv4. Everything that names the old address
then points at nothing. **🧙 Setup wizard → 🌐 IP change** finds it, shows it as a plan, changes
it step by step, checks the result from outside — or puts everything back.

🇷🇺 Russian version: [ip-change.ru.md](ip-change.ru.md)

## What depends on the address

What the code and the host have, measured for this mode (step 0 of the PR):

| Where | What | Who changes it |
|---|---|---|
| `.env` | `XRAY_PUBLIC_HOST` (alias `XRAY_SERVER_ADDRESS`), `HYSTERIA2_HOST`, `AWG_ENDPOINT_HOST`, `SOCKS5_HOST`, `MTPROTO_HOST`, `DEFAULT_PROXY_HOST` — **only** the keys whose value **is** the old address; a key that holds a DNS name is left alone | the root helper (a backup first) |
| WARP | the anti-loop route `<endpoint>/32 via <WAN gateway> dev <WAN>` that `vpn-bot-warp-routes add` pins in the main table **and** in the tunnel's table T — a new address usually comes with a new gateway; `reassert` does not re-pin it | the root helper (`ip route replace`, both tables) |
| the bot's A records | `dns_records`: the relays' origin (`fallback_origin`), the first setup's domain (`host`) — those whose content is the old address | the bot (services/dns.py: proxied=false, TTL 60) |
| the failover set | `failover_names` while the name points at the old address. Names that are at the spare server are not touched; their return to main writes the new address | the bot |
| the main IPv4 override | `schema_meta` `failover_main_ipv4` when it is the old address | the bot |
| relays | an agent's relay forwards to a **DNS name** (`parse_target_host` refuses an IPv4) and re-resolves it every 5 minutes (`vpn-relay-resolve.timer`): nothing to change; a hand-made relay without an agent may use `RELAY_UPSTREAM_IPV4` — the plan names it, change it on the relay | — |
| anomaly detection | excludes **only** the relays' source IPs (the database); the main server's address is in no list — nothing to change (a relay whose source IPs cover the old address is a warning) | — |
| UFW | the rule set is computed (`vpn-bot-ufw-apply`): no rule has a destination address; `deploy/host/ufw/extra.list` is empty on the live host. The plan searches `/etc/ufw/user*.rules` and **shows** any hit — never edits UFW, the forwarding works without it | — |
| netplan | a static record of the old address on the WAN interface: the address and the gateway are replaced with those that work now ([below](#a-static-netplan)) | the root helper |
| other host files | `/etc/danted.conf` (`external:` may be the address), xray's `config.json`, `/etc/hysteria/config.yaml`, nginx, the AWG server config, `/etc/hosts`: searched and **shown**. The bot writes no address there itself, so such a line is somebody's own | — |
| links | see [below](#links-on-a-dns-name) | — |

The SSH port and UFW's SSH rule are never touched.

## The drift detector

At startup and every `IP_DRIFT_CHECK_INTERVAL` seconds (600; `0` — off) the bot compares the
address it **expects** with two signals:

* the IPv4 on the WAN interface — the device of the default route (`ip -4 route show
  default`, `ip -4 -o addr show dev <it> scope global`; no privilege);
* the egress — what Cloudflare's `/cdn-cgi/trace` says the server's requests come from
  (`adapters/egress_ip.py`; a GET with no query and no cookie, the provider the bot already
  talks to for its DNS).

The expected address is in the database (`schema_meta` `ip_expected_ipv4`). The first check
stores it: the `failover_main_ipv4` override, else `XRAY_PUBLIC_HOST` / `HYSTERIA2_HOST` when an
IPv4, else what the host has. A **drift** is: the expected address is not on the interface (a
host with a second address keeps no drift while the expected one is still there); behind a NAT
(the interface holds only RFC 1918 / CGNAT addresses) the egress is the only signal. Both
signals naming the same new address alert at once; one signal alerts on the second check in a
row. Every superadmin gets **one** message per (expected, new) — also across restarts — with
**«🌐 Запустить смену IP»** (the plan, behind TOTP). The detector is silent while an `ipchange`
run is active or owes its report: its end moves the expected address. **«✅ … — ожидаемый»** on
the screen accepts an intended move without a run.

Audit (entity `system`): `ip_drift_detected`, `ip_expected_accepted`.

## The mode

`ipchange` (helper `scripts/wizard/vpn-bot-wizard-ipchange`, parameters `old` / `new` — kind
`ipv4` in both mode tables). Dangerous: TOTP before the plan and before «✅ Применить». Started
from its own screen (the addresses are worked out there) or by the drift alert's button.

**A step the bot does.** The root helper does the host's part. The bot's part (its database,
its Cloudflare token, its relays' key) it **asks** for: an `ask` line in the status file
(`vpn-bot-wizard-lib`, `ask_bot`), which the bot's monitor reads anyway; the bot answers into
`/run/vpn-bot/wizard/<run>.<nonce>.json` — its RuntimeDirectory, 0600. The helper reads it with
`O_NOFOLLOW`, only a regular file of the bot's user (or root), 64 KiB at most, of this run and
nonce, and removes it. The answer is data — a verdict and lines to show — never a command.

* **plan** — the facts of the host (the table above), then the bot's part: the A records and
  names it would rewrite, what it cannot (a name nobody manages, a relay without an agent), how
  many standalone keys carry the address. Refused: old = new, the new address not on the WAN
  (the host has not brought it up — a static netplan, [below](#a-static-netplan)), no
  Cloudflare token for records that must move, the bot not answering. Nothing to change —
  a no-op.
* **apply** — the plan recomputed (the host must be as the plan saw it); a **dead-man** is
  armed first whenever the host changes (`systemd-run --on-active=1900`: longer than apply +
  verify, so a merely slow run is rolled back by the runner, a run whose unit died by the
  timer); `.env` backed up and rewritten in place (comments, quotes and order kept, its mode
  and owner too); the WARP route replaced in both tables; then the bot's step — each write
  journaled **first** (`schema_meta` `ipchange_journal`), then made; a record that points at
  anything but the old or the new address is refused, never overwritten.
* **verify** — the new address on the WAN, `.env` and the routes as planned, a listener on
  `XRAY_PUBLIC_PORT`/tcp; then **from outside**: DoH sees the new address, and a relay's agent —
  those forwarding to a name that moved (the origin is one of them), the ones abroad first — forwards to the new address
  (`live_target`, after its 5-minute re-resolve) and its own check reaches it on
  `XRAY_PUBLIC_PORT`. The bot asks every 30 s for up to 15 minutes. No relay with an agent: the
  run says it checked the host only (yellow). Green: the dead-man is disarmed,
  `vpn-bot-subscription` and the bot restart to read `.env` (`--no-block`: the new process
  reports the run).
* **rollback** — the journal backwards: the routes as they were (deleted when there was none),
  `.env` from its backup, the dead-man disarmed (unless it **is** the dead-man). The bot puts
  its own writes back when it sees the run end without success (an after-finish hook,
  idempotent).

Steps of the progress (bot/progress.py): `.env` → WARP → the bot's DNS → the host's checks →
the outside check → the restart.

After a **success** the expected address is the new one, and when links still carry the old
address the screen offers **«📣 Разослать «обновите ключ»»** (never sent by itself, TOTP
`ipc_notice`): one message per owner of an ACTIVE **standalone** key whose link carries the old
address — direct VLESS/Hysteria2 keys when the links carry the address (with links on a name,
only the ones issued before the name), AWG configs when `AWG_ENDPOINT_HOST` was the address —
with a button per key (`key:open:<id>`). A subscription follows by itself; a relay key carries
the relay's host. One broadcast runs at a time (this one, REALITY's and the domain change's): a
second tap while it runs is refused («Рассылка уже идёт»), and a notice that could not be sent
(its keys unreadable, another broadcast running) stays pending.

Saved SOCKS5/MTProto links carry `SOCKS5_HOST` / `MTPROTO_HOST`: «Прокси» shows the new address
after the restart; the users who saved one re-open it.

Audit (entity `wizard`): the run's own rows, `ipchange_dns_applied`, `ipchange_verified`,
`ipchange_succeeded`, `ipchange_dns_rolled_back`, `ipchange_notice_sent` / `_dropped`.

## Links on a DNS name

Links whose host is a name survive an address change: only its A record moves. **🌐 Смена IP →
🔗 Ссылки на DNS-имя** (also «🛡 Отказоустойчивость → ⚙️ Дополнительно → 🔗 Адрес прямых ссылок» —
one way) puts the direct links on such a name. It is **its own, confirmed step**, because it
changes the host of every direct VLESS/Hysteria2 link.

* **What existed before.** `RelaySnapshot.direct_host` (`schema_meta` `failover_direct_host`)
  already replaced `XRAY_PUBLIC_HOST` / `HYSTERIA2_HOST` in every direct link the bot and the
  subscriptions render; it was a typed value checked only by DoH (the name resolves to main or
  a relay abroad). With `XRAY_PUBLIC_HOST` = an IPv4 — the live deployment — the failover does
  **not** move direct links: the names of the failover set go to the spare server, the direct links
  stay on main's banned address.
* **The names offered** — only names the bot rewrites itself: those of the failover set (they
  also move to the spare server when main is cut off) and the bot's own A records (rewritten on an IP
  change, not switched by the failover — the screen says so). Never the origin: it always points at
  main. A name must resolve to main now (or to a relay abroad while the names are there).
* **The impact**, shown before the confirmation (TOTP `links_to_name`): subscriptions follow on
  their next refresh; relay keys and AWG do not change; **standalone** direct keys were imported
  with the address — their owners get «обновите ключ» with a button per key **right away**
  (only those keys: not the subscription children, not the relay keys, not AWG).
* **«↩️ Вернуть адрес из .env»** — back (no notice: a name keeps working).

Audit: `links_to_name`, `failover_direct_host_changed`, `ipchange_notice_sent`.

## A static netplan

With **DHCP** (`dhcp4: true` — the cloud-init default of most VPS) the host takes a new address by itself. With a
**static** address in `/etc/netplan/*.yaml` two things can happen:

- **the new address is not on the server.** It has no network then: neither the detector nor the mode can run, and only
  the hoster's panel or console helps. The mode says so when it is asked for an address that is not on the interface;
- **the new address is up already, the file still names the old one** (somebody added it by hand). Everything works until
  the next reboot, which brings the old address back. The self-check's **`netplan`** item is red then, with the button
  **«🌐 Fix the address in netplan»**; it opens the plan of an ordinary run of this mode.

What the run does with netplan (the step «netplan»):

1. finds the one static record of the old address on the WAN interface and the gateway of the current default route;
2. copies the whole of `/etc/netplan` into the run's backups;
3. writes the new address and the gateway with `netplan set`, reads them back with `netplan get`;
4. checks the result with `netplan generate`; a failure puts the files back.

**`netplan apply` is never run**: the network works already, the record is for the next boot. The bot does not guess: several
static addresses, routes or a bond of one's own, a WAN that cannot be told — the run says what it has found and leaves
netplan alone. Other states of the self-check's item: dhcp4 🟢, a static address that is the current one 🟡 (a move of the
server will need the hoster's console), no netplan or the WAN not in it 🟢.
