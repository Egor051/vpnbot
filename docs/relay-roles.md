# Internal and external relays, failover from the inside

[Русская версия](relay-roles.ru.md) · the relay itself: [relay.md](relay.md) · the fallback mode:
[relay.md «Fallback mode (hub)»](relay.md#fallback-mode-hub)

**The goal.** A user in Russia does not depend on which foreign address is blocked today.

Everything here is **off by default**. With no internal relay, or with the switches off, the bot
behaves exactly as before («legacy»); the relay section says which of the two it is.

## Why the fallback mode is not enough

The fallback mode ([relay.md](relay.md#fallback-mode-hub)) moves DNS names from the main server to a
hub. The bot does it, from the main server. Two things follow:

* somebody has to notice from Russia that the main server is cut, and the bot sits on the other side
  of the cut;
* the switch waits for DNS (TTL 60, then `vpn-relay-resolve.timer`, 5 minutes), and flows the kernel
  already tracks keep going to the dead address.

A relay **inside** Russia sees the cut first and can act alone. That is the internal relay.

## Roles

| | internal | external |
|---|---|---|
| where | in Russia; clients connect to it | abroad |
| what for | the entry point of a client | a spare way to the main server (the hub is one) |
| chooses its upstream | itself, on the host | no: always the main server |

The role is `relays.location` (`internal` / `external`; schema v50). It is **not** `relays.role`
(`edge` / `hub`), which keeps its meaning: who the DNS names point at in the fallback mode. A hub is
always external.

The migration sets what the data tells: a hub → external; a relay managed through the hub
(`via_hub`), with 🇷🇺 in its label, or named `ru`, `ru1`, `ru-2`, … → internal. Anything else stays
unset, and the relay-roles screen asks on first open, offering the country of the relay's IP address
as a hint. An unset relay takes part in nothing below.

## The parts

```
                 ┌────────── internal relay (RU) ──────────┐
client ──443/udp─► nft DNAT ─► the CURRENT upstream         │
       ──2096────►                ├─ main                   │──► main server
       ──SOCKS5──►                └─ external relay ─► main  │
                 │ vpn-relay-failover.timer, every 30 s     │
                 └── status ──► bot (directly or via the hub)
```

### On the relay: `vpn-relay-failover`

A oneshot run by `vpn-relay-failover.timer` every 30 s. It needs no connection to the bot. Without
`/etc/vpn-relay/failover.json` (written by the agent when the bot switches the feature on) systemd
skips it, so a legacy relay runs nothing.

**The upstreams.** `main` is what the relay's `.env` names (`RELAY_UPSTREAM_HOST` / `_IPV4`), always
first. After it, up to four external relays in the order the admin set. An external relay named `main`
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
| dead: N failures in a row … | 3 | 2–10 |
| … within T seconds | 180 | 45·N–3600 |
| between two automatic switches, at least | 600 s | 60–86400 |
| automatic return to main after main is stable for | off | off, 600–86400 s |

* The switch goes to the first live upstream by priority. A candidate at the same address as the
  dead one is skipped (in the fallback mode main's own name points at the hub).
* It is **sticky**: while the current upstream lives, the relay stays on it, even when main is back.
  Main gets the traffic again by «↩️ Вернуть на основной», or by the automatic return when it is on.
* No live candidate → nothing changes, and the bot reports it.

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

`vpn-relay-apply check` fails (exit 13) when **any** forwarded TCP port does not connect. That is why
the hub forwards SOCKS5 only while the fallback mode is on. Internal relays need it always, so the
relay's `.env` gets `RELAY_OPTIONAL_TCP_PORTS`: a port listed there is forwarded like the others, and
its failed probe is a warning, not a failure.

### The agent (version 15)

| Request | What it does |
|---|---|
| `failover-set sni=… [port=…] fails=… window=… interval=… back=… via=<id>@<host>,…` | writes the config and runs one pass; `port=` only when `XRAY_PUBLIC_PORT` is not 443 |
| `failover-off` | back to main, config removed |
| `failover-return` | back to main now; refused when main does not pass the probe |
| `probe targets=<host>:<port>/<sni>,…` | TLS + HTTP from this relay's point of view (up to 8 targets) |
| `apply … opt=<ports>` | the optional ports above |

`status` carries `failover`: the current upstream, every upstream's last probe, the last switch and
its reason. The bot reads it directly or through the hub, as it does today.

### In the bot

«🛰 Relay» → «🧭 Роли и failover»: the mode (legacy / internal), each relay's role, the order of the
upstreams, the thresholds, the automatic return, and for each internal relay its current upstream. Every
change is behind TOTP (`relay_failover`).

* **Switching it on** starts with a plan: the ports each relay gets and the upstreams of the internal
  one. The external relays are prepared first. The wanted state is written before the first step: a
  relay that did not answer or refused is brought there by the bot itself (at most every 30 minutes),
  after its own restart too. A new external relay, another order and other thresholds reach the relays
  the same way.

* **Alerts**, in the form of the relay-network alert (one per event, one on recovery, kept across
  restarts): the relay switched; no live upstream; the relay cannot switch (an nft error).
* **The fallback mode still works.** An internal relay that says «main is dead» counts as a relay
  that does not reach the main server, so the automatic DNS switch for direct users still fires.
* **Proxies.** While an internal relay is alive, SOCKS5 links are handed out through it, by a DNS
  name of the bot's zone (default `px.<zone>`), never by address. When users already hold a proxy,
  the bot offers **one** announcement with the new link and sends it only after confirmation. The links
  change last: first the port on every relay (the hub too, when there is one: the internal relay may be
  on it by its own switch), then the relay reaches it, then the public DNS shows the
  name. It is a switch of its own. Switched off, the name points at the main server, so the links
  handed out keep working. The name is chosen once: a change of the server's domain does not change
  it, so the old zone is needed while links with that name are in use. After a change of `SOCKS5_PORT`
  the bot replaces the old port with the new one on the relays by itself.
  **Who can read the password.** SOCKS5 encrypts neither the login and password nor the traffic. On the
  direct way the network sees them; through a relay so does whoever has root on it (the same as the hub
  in the fallback mode). The screen says so before it is switched on. The VPN's own traffic is encrypted
  to a relay.
* **A dead internal relay.** Dead = its agent answers neither directly nor through the hub, and no
  other internal relay reaches it, for 5 passes. With another live internal relay the bot points the
  dead one's names (its host, the proxy name) at the live one; back by a button. Live here means that
  it passes traffic: its port 443 answered, or its agent reports a working forward. Of several, the one
  with every port the dead one had (the subscription, SOCKS5) is chosen. With no such relay
  there is nothing to move to: an alert. One internal relay that reaches it is enough
  for «alive»: every other one is asked. A name Cloudflare did not take is tried again after 5 minutes,
  then at longer intervals up to an hour, while the relay is dead. While its host points at the live
  relay, the dead one is «back» only when its own address or its agent answers. Names move only while
  something of this section is on: the failover, SOCKS5 through a relay, or the subscription's backup
  URL. A role the migration set is not enough by itself.
* **Telegram cannot be reached.** A message counts as told once at least one admin received it; until
  then the bot repeats it on the next passes. The move of the names does not wait for Telegram.
* **A relay restored or reconfigured** with fewer ports than the settings need gets them back: the bot
  compares with what the relay reports, not with what it was once told.
* **Anomaly detection** already excludes the addresses of every relay, whatever its role.

### Subscriptions for Russia

Two things are guaranteed and **checked from the internal relay**, every 30 minutes, not from the
main server:

1. **Two update URLs.** The usual one and a backup, `https://<internal relay's name>:2096/sub/…`.
   The backup is sent to the client as `fallback-url` and shown on the subscription's card.
   (Happ reads the header only with a Provider ID; elsewhere the user adds the link by hand.)
   Switching the failover on adds it when an internal relay has a DNS name; a button of its own turns
   it off. When none has a name, that is a problem of the check, with an alert.
   **What a subscription risks.** The backup's name points at the relay, so whoever has root on the relay
   can get a certificate of their own for it and answer in the server's place. That gives them the tokens
   of the subscriptions updated through this address, and a token gives the VPN keys. The same holds for
   `fallback-url` through the hub. The screen says so before it is switched on. A relay you do not trust
   as much as the main server should not be the backup address.
2. **At least two independent ways to the keys** — two different first hops: an internal relay, the
   main server directly, an external relay. Checked for every active subscription by the keys it
   **has**: a relay just added to a template is a way only after «🔁 Применить к существующим». When
   only one way is possible, that is an alert, not silence. A subscription whose keys all go through
   relays that are switched off serves nothing: an alert of its own.

The check runs while the failover is on, or by «🔍 Проверить из РФ сейчас». An internal relay the main
server cannot reach directly is asked through the hub. The alert comes after three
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
relay (they all arrive from its address), as it already does behind a hub.

## Where this differs from the original idea

* «Main first» means the relay's configured upstream, not a fixed address: a domain or address
  change of the main server reaches the relay the way it does today.
* No Hysteria2 service account; see above.
* The automatic switch counts its minimum interval from the last **automatic** switch: a manual
  return never delays the next automatic one beyond it.

## Rolling back

Switch the features off on the same screen: every internal relay returns to its configured upstream
and its config file is removed. Proxy links by name keep working: the name moves to the main server. A relay
deployed to an older release ignores `failover.target`; its next `apply` goes to the configured
upstream.
