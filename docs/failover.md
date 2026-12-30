# 🛡 Resilience: relays in Russia and abroad, the spare server, the DNS names

[Русская версия](failover.ru.md) · the relay itself: [relay.md](relay.md)

**The goal.** A user in Russia does not depend on which foreign address is blocked today.

It **switches itself on** as soon as there is something to switch on ([below](#it-switches-itself-on)); by
that alone nothing moves. SOCKS5 through a relay is the one part that stays off until you ask for it.
After «⏹ Выключить» the bot changes no DNS record and no relay's upstream by itself, and does not switch
anything on again.

Everything is on **one screen**, «🛰 Relay» → «🛡 Отказоустойчивость» ([below](#the-screen)). The interface
says «запасной сервер» and «отказоустойчивость»; the code, the files and this page also use their
technical names: *failover* (a relay's own choice of its upstream), *failover set* (the DNS names the
bot moves), *upstream* (the server a relay forwards to), *origin* (main's service name).

## Who forwards where

The TSPU drops the main server's address at the Russian border **in both directions**: clients in
Russia, the relays in Russia and the main server cannot reach each other. A relay abroad still
reaches both sides.

```
usual:                                       main is cut off from Russia:

client ─► relay in Russia ─► main            client ─► relay in Russia ─► relay abroad ─► main
client ─► relay abroad ────► main            client ─► relay abroad ─► main
client ─► a DNS name ──────► main            client ─► a DNS name ─► the spare (a relay abroad) ─► main
```

* A relay **abroad** (external) always forwards straight to main, by the [origin](#the-origin) name.
  Never to another relay.
* A relay **in Russia** (internal) forwards straight to main. Only while main does not answer from
  Russia — to **one** live relay abroad, and that one to main. Main works steadily again → back to the
  straight way. Never to another relay in Russia.
* So there is at most one relay after the one in Russia, and no loop.

`services/relay_topology.py` checks this before **every** change of an upstream, whoever asks for it:
the bot or an admin on the relay's page. A name nobody here knows is judged by the address public
resolvers give for it. After the bot moved an external relay, the address the relay itself reports
must be main's; otherwise it is put back.

**The way is told by the address, not by the name.** A relay that forwards to a name the bot has
pointed at he2 goes through he2, whatever the name says.

**When main itself is down,** nothing here helps: every way ends on the main server. The relays keep
their upstreams, the DNS names stay where they are, and you get the usual alert. The scheduled reboot of
main looks the same: for a minute or two every upstream is «dead» at once, because the spare servers lead
to main too. It causes no [switch](#on-the-relay-vpn-relay-failover) and no [message](#in-the-bot).

## Two halves, one switch

Two mechanisms save different people, so they are switched on and off together:

| | who is saved | who acts | how fast |
|---|---|---|---|
| **the relay's own choice** | keys through a relay in Russia | the relay itself, without the bot | about 2 minutes |
| **the DNS names** | keys and subscriptions on a DNS name of main | the bot | 10 minutes, then the DNS (TTL 60) |

A key with main's **IPv4** in it is saved by neither: see [Direct keys](#direct-keys-with-mains-ipv4).

There is **no role «hub»** any more. A relay has only a place: `relays.location`, `internal` /
`external`. The [spare server](#the-spare-server) is chosen by the bot. An unset relay takes part in
nothing below; «⚙️ Дополнительно» → «🗺 Где стоят relay» asks about it, with the country of its address as a hint.

### It switches itself on

`services/failover_start.py`. No button is needed: the bot switches on what is ready, and the other half
when that is ready too.

| What there is | What is on |
|---|---|
| a relay abroad and a relay in Russia whose agent can do it | the relays' own choice |
| a relay abroad, the DNS API token and the [origin](#the-origin) | the DNS names |

* **When it looks**: at startup, a minute after the last change (a relay added or paired, its place, the
  token, the origin, the names, a finished run of a wizard) and on every pass of the health loop. It is the
  same operation as «▶️ Включить», by the bot itself: `relay_failover_enabled` in the audit without a user.
* **It moves nothing.** The DNS names stay, every relay's traffic goes the way it went. Only when main is
  cut off do the thresholds below begin to count. An external relay that forwards somewhere else than to
  main would be moved by it: the bot does not start, says why once and waits until that relay forwards to main.
  A relay in Russia that goes through a spare stays there.
* **It waits** for a switch of the names, for names that are at a spare, for the drill, a change of the domain or
  of the IP address, a running task of the server, an update of a relay and one of all servers, from its start to its end, and the installation of a relay by the bot.
* **A relay without a place** is not guessed about: the bot asks once, with «🏠 в РФ» / «🌍 за рубежом» and the
  country of its address as a hint.
* **The subscriptions' [backup address](#subscriptions-for-russia) is only offered**, with a button in the message
  and what a relay can do with it: the tokens that went through it cannot be taken back.
* **One message** when it is on: what works, what is not ready and why. A relay that refused the settings
  is tried again, not sooner than in 30 minutes; one reason is told once. A message nobody received is sent
  later. A bot restarted half-way goes on.
* **«⏹ Выключить» is your decision**, kept as one: nothing is switched on, asked or told until «▶️ Включить»,
  over restarts and updates. On a server from before this the last of `relay_failover_enabled` /
  `relay_failover_disabled` in the audit decides.
* The thresholds, the pauses, the automatic return and the order of the spares are never touched by it.

### Every relay abroad is ready beforehand

At the moment main is cut off it is too late to prepare anything. So while the failover is on, **every**
external relay:

* forwards to the origin name;
* has the VPN ports open: `XRAY_PUBLIC_PORT` and, while the subscription is on, `SUBSCRIPTION_PUBLIC_PORT` (TCP),
  `HYSTERIA2_PORT` (UDP);
* has the proxies' ports open (`SOCKS5_PORT`, `MTPROTO_PORT` of the modules that are on), as
  [optional ones](#socks5-must-not-look-like-a-dead-upstream);
* holds the jump line that lets the bot manage the relays in Russia through it
  ([relay.md](relay.md#managing-a-relay-through-another-one)).

The bot keeps it so: a relay that was unreachable, was added later or lost a port is brought there in
the background, at most every 30 minutes. Other ports of a relay are left alone. A port you opened by
hand that equals the configured `SOCKS5_PORT` or `MTPROTO_PORT` counts as the bot's.

## The screen

**🛰 Relay → 🛡 Отказоустойчивость.** Everything on it is counted from the configuration and the last answers
of the relays at the moment it is opened (`services/failover_outlook.py`).

* **On or off** — one switch for both halves. While something is missing it says «Включится само, когда: …», with
  the button of the setting that is needed. «▶️ Включить» is there only after «⏹ Выключить».
* **«Сейчас»** — where the DNS names point and the way of every relay, by the **address** it forwards to:
  `ru1 → he2 (203.0.113.22) → main`.
* **«Если упадёт main / he2 / he3 / ru1»** — what happens then: which spare server takes over, how soon, what
  stops working. ⚠️ marks everything that has no other way: no live spare server, a relay in Russia that is
  the only one, keys with main's IPv4, main itself switched off.
* **🔀 Порядок запасных серверов** — the common order of the relays abroad.
* **🔍 Проверить из РФ** — [the check of the subscriptions' addresses](#subscriptions-for-russia) from a relay
  in Russia, now.
* **🧪 Учебная проверка** — [below](#the-drill).
* **⚙️ Дополнительно** — the thresholds, the pause and the automatic return, where the relays stand, the
  names, the DNS API token, the IPv4 addresses, the origin, the direct links' address, the subscription's
  backup address, SOCKS5 through a relay, moving the names by hand, the setup wizard.

The buttons to bring something back (the names, a relay in Russia) appear only while there is something to
bring back. Buttons of the two screens before it, in old messages, open this one and change nothing.

Every change is behind TOTP (`relay_failover`, for the names `fallback_switch`, `fallback_origin`, `fallback_token` and `fallback_settings`).

### The drill

«🧪 Учебная проверка» shows that the spare server really works before it is needed: a relay in Russia goes
through it for **2 minutes** and comes back. The clients of that relay reconnect twice; nobody else notices
anything, no DNS record is touched.

1. The plan names the relay, the spare and what happens; then TOTP.
2. The relay itself checks main and the spare, goes to the spare and starts its own clock
   (`failover-drill`, agent 18).
3. The bot checks that traffic passes: the relay's port 443 answers with the decoy site **through** it, from
   main or, when main does not reach the relay, from another relay.
4. After 2 minutes the relay goes back to main and the bot makes sure it did.
5. The report, in the same message: ✅ passed, ⚠️ not finished, ❌ with the reason. The last one stays on the
   screen.

**The return does not depend on the bot.** The relay's 30-second timer ends the drill: when the time is up,
at the first failed probe of the spare, or when its clock jumps. When traffic does not pass, the bot returns
the relay at once. A bot restarted in the middle goes on in the same message; a drill that ended without it
is reported as «не доведена до конца», because nobody watched the traffic. The one case without a return:
main stopped answering meanwhile. The relay waits for it 5 minutes and then stays on the spare: a real switch
now, with the usual rules of the return.

A drill is no switch for the rules: it does not start the pause between switches and sends no alert.

It is refused, and nothing moves, while the names are at a spare server, while the relay is not on main,
while its traffic is broken already, while main or the spare does not pass the relay's probe, with an agent
older than 18, and while another drill is running.

## The DNS names

**⚙️ Дополнительно**, «DNS-имена». «🧭 Настроить имена» leads through the steps the first time.

### The spare server

The first **live** external relay in the admin's order (the same order the relays in Russia use). It must
have an agent, be switched on and pass the preflight. One that fails it is passed over for the next one,
and the report says why. While the names point at a relay it stays the spare for as long as it can
serve: a spare that works is not left for a «better» one. **All** clients who use the names go through
it, so size `RELAY_CONNTRACK_MAX` ([relay.md](relay.md#conntrack)) and the link of **every** external
relay for that.

While the names point at a relay it cannot be deleted, have its agent detached, or be moved to «in
Russia».

### The origin

A separate name (`origin.example.net`) that **always** points at the main server's IPv4 and is **never**
in the failover set. Every relay forwards to it. With a name of the set instead, the spare would forward
to a name that points at itself: a loop, and every client loses the connection.

«🎯 Служебное имя main (origin)» suggests `origin.<the zone of HYSTERIA2_SNI>`. The bot creates or corrects its A
record (`proxied=false`, TTL 60) and waits until public resolvers answer main's IPv4. Then the relays go
to it in the background. The loop is checked again before every switch.

### The DNS API token

Cloudflare's API, an **API token** with **«Zone · Zone · Read»** and **«Zone · DNS · Edit»** on the names'
zone (the zone is found by its name, which needs Zone Read). It is the bot's **one** token: the
certificate's DNS-01 and the bot's own records use the same file and the same check — before it is stored
it is verified, the zone must be visible and readable, and a TXT probe is created and deleted
([certificate.md](certificate.md#the-cloudflare-token-one-per-bot)).

It is entered only in the admin panel: no `.env`, no CLI. The message with it is **deleted at once**; if
Telegram refuses, the bot asks to delete it by hand. It is stored in
`/etc/vpn-bot/dns_failover/cloudflare_token` (0600, owned by the bot's user, no symlinks). Logs and the
audit never carry it, only a fingerprint (8 hex of its sha256). In the helper-nonroot model
(`ProtectSystem=strict`) create the directory first:

```bash
install -d -m 0700 -o vpn-bot -g vpn-bot /etc/vpn-bot/dns_failover
```

and let the unit write it: `ReadWritePaths=-/etc/vpn-bot/dns_failover` (already in
`deploy/vpn-bot.nonroot.example.service`).

### The failover set

The names whose A record is switched (table `failover_names`). The bot suggests `HYSTERIA2_SNI` (the
subscription's and the Hysteria2 certificate's domain), a DNS-named `XRAY_PUBLIC_HOST` and the names
relays forward to, each with why. The origin and an external relay's host cannot join. The addresses are
derived: main — `XRAY_PUBLIC_HOST`, else `HYSTERIA2_HOST` when an IPv4; a relay — its host, else its SSH
address, else its single /32 source IP. Both can be overridden while the names are at main; a relay's
override is kept per relay.

### A switch

By an admin (confirmation + TOTP) or by the bot, the same steps:

1. **preflight** — the token is active; every name has **exactly one** A record, **not proxied**, that
   points at main, at a relay of ours abroad or where the bot wrote it last (a foreign address is never
   overwritten silently); the spare's agent answers, its own check **reaches main** on every VPN port, it
   forwards to the origin **now** and the origin is main (by public resolvers and by the relay's view).
   An AAAA record is a warning. A failed preflight changes nothing;
2. where the names go is **written down** — a bot restarted half-way knows what to finish;
3. the jump lines, then every A record → the spare's IPv4;
4. **DoH check** (cloudflare-dns.com and dns.google, never the system resolver), up to 30 s;
5. the report per name: ✅ / ⏳ resolvers still give the old address / ❌ with the reason.

What a write did is kept **per name**. A switch that did not reach every name is finished by the bot
itself (every 10 minutes) or by «🔁 Завершить переключение имён». Audited: `failover_enabled`, `failover_disabled`,
`failover_resumed`, `failover_name_added` / `_removed`, `failover_token_set` / `_deleted` / `_rejected`,
`failover_preflight_failed`, `failover_setting_changed`, `failover_direct_host_changed`.

### What the bot does by itself

`services/fallback_auto.py`, on every pass of the health loop (`RELAY_HEALTH_INTERVAL`; `0` switches these
automatics off).

* **To the spare.** Every relay in Russia is cut off from main (its own check says so, or main reaches
  neither its port nor its agent, or it left main itself and still finds it dead) for **3 passes and at
  least 10 minutes**, while main sees a spare alive.
* **To the next spare.** The one in use does not answer main, cannot reach main, or no relay in Russia
  gets through to it: **2 passes and 4 minutes**.
* **Back to main.** The relays in Russia are asked about main by the origin name on every pass: TLS and
  **32 KB of data** (`probe deep=1`, agent 17). One «no» starts the wait anew, so does a failure of the
  relay's own 30-second probes. No data, a relay that does not answer or an older agent is **not** a
  «yes»: nothing returns. The wait is «возврат» of the thresholds, 6 hours by default; «выключен» — by
  hand only. One exception: **no spare is alive at all** — then main takes the names as soon as it
  answers from Russia for 4 minutes, because it is the only way in.
* **Pauses.** Between main and a spare, both ways, at least an hour (or the threshold's pause when it is
  longer) since the last switch **by anybody**. It survives a restart.
* **Messages.** One per event. A switch never waits for Telegram: a message nobody received is sent later.
* Without a relay in Russia nobody can tell what works there, so nothing moves by itself.

After «⏹ Выключить» the bot moves no name: with main cut off it **suggests** the switch once, with a button.

### Direct keys with main's IPv4

Subscriptions follow the DNS by themselves. A **single** direct key (VLESS / Hysteria2) was imported with
the address of `.env`; when that is an IPv4, no switch of the names moves it. The screen shows how many
such keys there are and how many **people** hold them (an upper bound: somebody may have re-imported).

«🔗 Адрес прямых ссылок» opens **🌐 Смена IP → 🔗 Ссылки на DNS-имя**: new links carry a name of the
failover set, and the owners of the old keys are asked to import theirs again. Nothing changes without
that confirmation ([ip-change.md](ip-change.md#links-on-a-dns-name)). An existing key keeps working for as
long as the main server is reachable: REALITY and Hysteria2 do not depend on the address in the link.

### The proxies' address

SOCKS5 (and MTProto, when on) is handed out as `SOCKS5_HOST:SOCKS5_PORT`, main's address. While the names
are at a spare that forwards the port, everything the bot shows — host and port, `socks5://…`,
`t.me/socks`, `t.me/proxy` — carries **the spare's IPv4** and the same port
(`services/proxy_endpoint.py`, one source). Logins, passwords and secrets do not change.

* **Why an IPv4 and not a name:** a name needs DNS on the client, which is exactly what is unreliable
  there; and this is the address the switch writes into the A records, so both move together.
* **A spare without the port** does not block the switch: the VPN goes first, the users keep main's
  address and the report says so.
* **Links people saved** do not move by themselves. After a switch the screen offers «📣 Разослать
  пользователям с прокси новую ссылку»: the number of recipients, the text, TOTP. Never sent by itself.
* **danted sees the relay's address.** `client pass` / `socks pass` must let it in (the template has
  `from: 0.0.0.0/0`); a fail2ban of your own on danted needs the external relays in `ignoreip`.
* **TCP CONNECT only.** danted answers UDP ASSOCIATE with its own address. Telegram needs TCP only.

With SOCKS5 [through a relay in Russia](#in-the-bot) the links carry a DNS name instead, always.

## The parts

```
                 ┌────────── internal relay (RU) ──────────┐
client ──443/udp─► nft DNAT ─► the CURRENT upstream         │
       ──2096────►                ├─ main                   │──► main server
       ──SOCKS5──►                └─ external relay ─► main  │
                 │ vpn-relay-failover.timer, every 30 s     │
                 └── status ──► bot (directly or via an external relay)
```

### On the relay: `vpn-relay-failover`

A oneshot run by `vpn-relay-failover.timer` every 30 s. It needs no connection to the bot. Without
`/etc/vpn-relay/failover.json` (written by the agent when the bot switches the feature on) systemd
skips it.

**The upstreams.** `main` is what the relay's `.env` names (`RELAY_UPSTREAM_HOST` / `_IPV4`), always
first; the bot sets the [origin](#the-origin) there. After it, up to four external relays in the order the admin set. An external relay named `main`
is listed there as `relay-main`: `main` in this list is always the main server.

**One probe** of one upstream (a bare TCP connect proves nothing: the TSPU lets handshakes through
and cuts later):

1. TLS on the VPN port (`XRAY_PUBLIC_PORT`, 443 by default) with the working SNI, the certificate verified;
2. HTTP through it, answered by the decoy site: requests over the **one** connection until 32 KB
   came back. A transfer that stalls or ends half-way is a failure (that is what «cut after N
   kilobytes» looks like);
3. a TCP connect to `:2096`, when that port is forwarded.

All three pass → alive. SOCKS5 and UDP are probed too but only **reported**: a stopped danted on the
main server must not look like a dead upstream.

**UDP / Hysteria2, the limitation.** The probe is a QUIC packet of a reserved version: every QUIC
server answers it with Version Negotiation (RFC 9000 §6), without credentials. It proves that UDP
passes both ways, not that Hysteria2 would authenticate or that a long flow is not throttled. A
service account was considered and rejected: a real Hysteria2 handshake needs a client on every
relay (the standard library has no QUIC) and a password there. So UDP never decides a switch.

**The relay's own network first.** When the current upstream fails, the helper asks
`vpn-relay-netcheck` ([relay.md](relay.md#when-the-relays-network-is-broken)). `dns` or `egress` means
the relay itself is cut off: the failure is not counted, the counters restart, nothing switches, and
the bot tells the admin about the relay's network (the alert that exists already).

**When it switches.**

| Rule | Default | Allowed |
|---|---|---|
| main is cut off: N failures in a row, with another upstream alive in each of these passes … | 3 | 2–10 |
| … within T seconds | 180 | 45·N–3600 |
| between two automatic switches, at least | 600 s | 60–86400 |
| automatic return to main after main is stable for | 6 h (set by the bot) | off, 600–86400 s |

* The switch goes to the first live upstream by priority. A candidate at the same address as the
  dead one is skipped.
* It is **sticky**: while the current upstream lives, the relay stays on it, even when main is back.
  Main gets the traffic again by the automatic return, or by «↩️ <relay>: вернуть на main».
* Another address behind main's name (main moved) has to prove itself from the start.
* **Main is down, or main is cut off.** The external relays forward to main, so a pass in which every
  upstream is dead means main itself, not the way to it. Such a pass starts the count for a switch again
  (`cut_off` in the state file): failures collected while main rebooted do not end in a switch. A real
  block of main with a live spare server switches after the same N passes as before.
* Right before a switch the relay probes the current upstream once more: a pass probes it before the
  others, and it may have come up while they were probed. It answers → no switch.
* No live candidate → nothing changes. After N failures in a row the relay's state is `dead`, and the bot
  [reports](#in-the-bot) it unless it passes by itself.

**How it switches.** `vpn-relay-apply failover-set <id> <ipv4>`, under the same lock as every other
change of the relay's tables:

1. the choice is written to `/etc/vpn-relay/failover.target`; from then on `apply`, `check` and a
   reboot use this address, and `resolve` leaves it alone;
2. one atomic nft transaction replaces table `ip vpnrelay`, so every forwarded port (443 TCP and UDP,
   2096, SOCKS5) moves together; when nft refuses it, the previous choice is restored;
3. `conntrack -D` drops the tracked flows to the old address, TCP and UDP, so clients reconnect at
   once instead of sending into the old mapping.

While the relay is on a backup upstream, `resolve` changes nothing and the «main confirms the filter»
probe ([relay.md](relay.md#main-confirms-the-filter-post-relayssh-probe)) does not run: the main server
would see the external relay's address and test SSH there, not here.

The input filter is not part of this transaction: a failover can never cost SSH access. Without the
`conntrack` tool the switch still happens and only step 3 is missing (clients reconnect after their
own timeouts); the relay deploy installs the package, and the relay's status says when it is absent.

### SOCKS5 must not look like a dead upstream

`vpn-relay-apply check` fails (exit 13) when **any** forwarded TCP port does not connect. The relays
forward the proxies' ports all the time, so the relay's `.env` gets `RELAY_OPTIONAL_TCP_PORTS`: a port listed there is forwarded like the others, and
its failed probe is a warning, not a failure.

### The agent (versions 15, 17 and 18)

| Request | What it does |
|---|---|
| `failover-set sni=… [port=…] fails=… window=… interval=… back=… via=<id>@<host>,…` | writes the config and runs one pass; `port=` only when `XRAY_PUBLIC_PORT` is not 443 |
| `failover-off` | back to main, config removed |
| `failover-return` | back to main now; refused when main does not pass the probe |
| `failover-pin to=<id>` | agent 17. Main's **name** points at that external relay now: call the upstream by its own name from here on. The traffic stays where it is; refused when it is not there |
| `failover-drill to=<id> seconds=<60..300>` | agent 18. [The drill](#the-drill): to that external relay, and back by the relay's own timer; refused when the relay is not on main or either server does not pass the probe |
| `probe [deep=1] targets=<host>:<port>/<sni>,…` | TLS + HTTP from this relay's point of view (up to 8 targets); `deep=1` (agent 17) — 32 KB of data as well |
| `apply … opt=<ports>` | the optional ports above |

`status` carries `failover`: the current upstream, every upstream's last probe, the last switch and
its reason, the last drill. The bot reads it directly or through an external relay.

### In the bot

What stands behind [the screen](#the-screen). The order of the external relays is one: the upstreams of the
relays in Russia and the spares for the DNS names.

* **Switching it on** starts with a plan: the ports each relay gets and the upstreams of the internal
  one. The external relays are prepared first. The wanted state is written before the first step: a
  relay that did not answer or refused is brought there by the bot itself (at most every 30 minutes),
  after its own restart too. A new external relay, another order and other thresholds reach the relays
  the same way.

* **Alerts**, in the form of the relay-network alert (one per event, one on recovery, kept across
  restarts): the relay switched; no live upstream; the relay cannot switch (an nft error).
* **«Neither main nor any spare server answers»** is sent only when it lasts: at least 2 minutes under the
  eyes of the running bot, and in two reports of the relay about **different** passes. After a reboot of main
  the first thing the bot reads is the report the relay wrote while main was down; a minute later the report
  is another one, and there is no message at all, only a line in the log. A restart of the bot starts the
  count again.
  * Until the trouble is confirmed, and until a reported one is over, the bot asks this relay **once a
    minute**, without waiting for the health loop (`RELAY_HEALTH_INTERVAL`). So «works again» comes 1–2
    minutes after the recovery.
  * When every upstream is dead, the message says that it is most likely main itself. When only the
    subscription's port is closed on all of them, it says that the VPN port answers and the subscription's
    port does not work: a probe asks the VPN port first.
  * The relay needs no update for this: it works the same with the agent it has.
* **Switching it off** returns every relay in Russia to main. Names that are at a spare **stay there**
  until you return them with «🟩 Вернуть имена на main»: a switch-off must not send people into a blocked way.
* **SOCKS5 through a relay in Russia** («🧦 SOCKS5 через relay»). While an internal relay is alive, SOCKS5 links are handed out through it, by a DNS
  name of the bot's zone (default `px.<zone>`), never by address. When users already hold a proxy,
  the bot offers **one** announcement with the new link and sends it only after confirmation. The links
  change last: first the port on every relay (an internal one may be on an external one by its own
  switch), then the relay reaches it, then the public DNS shows the
  name. It is a switch of its own. Switched off, the name points at the main server, so the links
  handed out keep working. The name is chosen once: a change of the server's domain does not change
  it, so the old zone is needed while links with that name are in use. After a change of `SOCKS5_PORT`
  the bot replaces the old port with the new one on the relays by itself.
  **Who can read the password.** SOCKS5 encrypts neither the login and password nor the traffic. On the
  direct way the network sees them; through a relay so does whoever has root on it. The screen says so before it is switched on. The VPN's own traffic is encrypted
  to a relay.
* **A dead internal relay.** Dead = its agent answers neither directly nor through an external relay, and no
  other internal relay reaches it, for 5 passes. With another live internal relay the bot points the
  dead one's names (its host, the proxy name) at the live one; back by a button. Live here means that
  it passes traffic: its port 443 answered, or its agent reports a working forward. Of several, the one
  with every port the dead one had (the subscription, SOCKS5) is chosen. With no such relay
  there is nothing to move to: an alert. One internal relay that reaches it is enough
  for «alive»: every other one is asked. A name Cloudflare did not take is tried again after 5 minutes,
  then at longer intervals up to an hour, while the relay is dead. While its host points at the live
  relay, the dead one is «back» only when its own address or its agent answers. Names move only while
  something of this section is on: the failover, SOCKS5 through a relay, or the subscription's backup
  URL. A place the migration set is not enough by itself.
* **Telegram cannot be reached.** A message counts as told once at least one admin received it; until
  then the bot repeats it on the next passes. The move of the names does not wait for Telegram.
* **A relay restored or reconfigured** with fewer ports than the settings need gets them back: the bot
  compares with what the relay reports, not with what it was once told.
* **Anomaly detection** already excludes the addresses of every relay.

### Subscriptions for Russia

Two things are guaranteed and **checked from the internal relay**, every 30 minutes, not from the
main server:

1. **Two update URLs.** The usual one and a backup, `https://<internal relay's name>:2096/sub/…`.
   The backup is sent to the client as `fallback-url` and shown on the subscription's card.
   (Happ reads the header only with a Provider ID; elsewhere the user adds the link by hand.)
   «▶️ Включить» adds it when an internal relay has a DNS name — the plan says so; when the bot switched the
   failover on by itself, it offers the address with a button. A button of its own turns it off.
   When none has a name, that is a problem of the check, with an alert.
   **What a subscription risks.** The backup's name points at the relay, so whoever has root on the relay
   can get a certificate of their own for it and answer in the server's place. That gives them the tokens
   of the subscriptions updated through this address, and a token gives the VPN keys. The same holds for
   `fallback-url` through the spare server. Every way to switch it on says so first: the plan of «▶️ Включить», the
   button of the address and the bot's offer. A relay you do not trust as much as the main server should
   not be the backup address.
2. **At least two independent ways to the keys** — two different first hops: an internal relay, the
   main server directly, an external relay. Checked for every active subscription by the keys it
   **has**: a relay just added to a template is a way only after «🔁 Применить к существующим». When
   only one way is possible, that is an alert, not silence. A subscription whose keys all go through
   relays that are switched off serves nothing: an alert of its own.

The check runs while the failover is on, or by «🔍 Проверить из РФ». An internal relay the main
server cannot reach directly is asked through an external one. The alert comes after three
failed checks in a row, the recovery after two good ones. A relay whose own network is broken judges
nothing.

The certificate must cover the backup's name. While it does not, clients are **not given** the address:
the screen and «Проверка из РФ» say so, the button «🔐 Выпустить с *.<domain>» leads straight to the
plan of the reissue, and after the issue the address is given by itself. With several internal relays
the first covered one is taken. While the certificate cannot be read the previous decision stands
([certificate.md](certificate.md#which-address-may-be-given-to-clients)).

A relay cannot connect to its own forwarded port. With two internal relays each checks the other's;
with one, the check goes through its current upstream with the backup's name, which covers
everything except the client's own hop to the relay, and the report says so.

The subscription's request limit counts by token, not by address, for clients behind an internal
relay (they all arrive from its address), and behind an external one while the failover is in use.

## After the update to schema 53

The update moves nobody:

* **no DNS record is written.** Names that are at the former hub stay there; it is the spare in use and the
  first one of the common order;
* **`relays.role` is gone.** The former hub is external; its upstream becomes the origin;
* the automatic switch of the names stays on where it was on. Where the names had been moved **by hand** and
  the relays' own failover is on, the automatic return is on as well;
* **an external relay** whose upstream was not the origin is moved to the origin in the background, once
  the failover is on. It goes straight to main from then on;
* **a relay in Russia** goes on along the way it goes. If it forwarded to a name the bot had pointed at the
  former hub, it called that way «main». After its agent is updated to 17 the bot first tells it what that
  upstream is called (`failover-pin`), and only then changes its upstream to the origin: the traffic stays
  where it was. It comes back to main by the ordinary rule, after main worked long enough.

**Until the agents are updated to 17** (each relay's «⬆️ Обновить агент») nothing returns by itself, and a relay
in Russia keeps its old upstream name. Everything else works as before the update.

## Limits

* The automatic switch counts a relay's minimum interval from its last **automatic** switch: a manual
  return never delays the next automatic one beyond it.
* No Hysteria2 service account; see above.
* IP anomalies of clients who come through a relay are not seen: they arrive from its address.

## Rolling back

Switch the failover off on the same screen: every internal relay returns to its configured upstream
and its config file is removed. Return the DNS names with «🟩 Вернуть имена на main». Proxy links by name keep
working: the name moves to the main server. A relay deployed to an older release ignores
`failover.target`; its next `apply` goes to the configured upstream.

The bot rolled back to a release with schema 52 or older gets the database of the backup made before the
update ([version-rollback.md](version-rollback.md)): the role `hub` and the settings of that moment.
Return the names to main first, when they were moved after the update.
