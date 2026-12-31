# Access limits: the pause

An access can be stopped for a while and given back **as the same access**: the same link, UUID, password and
address. A revoke is still for good.

🇷🇺 Русская версия: [access-limits.ru.md](access-limits.ru.md)

This is the core. The bot has no buttons for the pause yet: they come with the next steps, together with a traffic
quota and a term that can be extended. Until then nobody is paused.

## What stops an access

| # | Reason | What it stops | How it ends |
|---|---|---|---|
| 1 | the person is paused | every key, every subscription, SOCKS5 | by hand or at the time that was set |
| 2 | the subscription is paused | its keys | the same |
| 3 | the key is paused | the key | the same |

Several can hold at once: the first one in this order is shown, and the access returns when none is left. While a
person is paused nothing new is issued to them either.

A stopped key has the status `suspended`. It is a status and not a mark next to `active` on purpose: whatever gives
access looks for exactly `active`, so a new place cannot forget to ask.

A pause does not stop the clock of the term: a key whose term ends meanwhile is revoked like a working one.

MTProto has no pause: an access that is there goes on, a new one is refused. The endpoint of a paused subscription
answers the same empty `404` as for a revoked one.

## What each backend does

| | The stop | The return |
|---|---|---|
| **Hysteria2** | the next handshake is refused at once; live sessions are ended through the Traffic Stats API. One kick ends one session, at its next traffic, so the bot asks who is online and repeats it every minute until no session is left. Without the API a session lives until its client reconnects | a write to the database |
| **Xray** | the clients leave the config, all of them with one write per inbound, and the running core. A new connection is refused, an open one lives on, and on Xray 26.12.22 it ends at once. Their shortIds stay | the same clients with one write: UUID, label, `flow`, shortId |
| **AmneziaWG** | the peer is removed, its address stays taken | the same peer with the same address |
| **SOCKS5** | the Linux user is locked | the same password is set, which unlocks it |

**Xray** changes the clients alone (`xray api rmu` and `adu`), the inbound is not rebuilt. Nobody else's connection
breaks, and an app that did not close its own during the pause goes on in it after the return. When the core did not
confirm every one of them, the inbound is rebuilt
([what that breaks](deployment.md#open-connections-when-a-key-changes)). With `XRAY_APPLY_MODE=restart` or `reload` the
core restarts, as when a key is issued.

**The order of the writes** makes an interrupted change safe. A stop is written to the database first, then the
backend is told, then the time of its answer is stored. A return goes the other way: first the backend, then the
status. What did not reach a backend is repeated every minute, when a degraded backend has recovered, and at the
start of the bot. At the start every stopped access is closed once more: the database or a config may have come from a
backup.

## What does not forget a stopped access

- **REALITY** and **«🚨 Компрометация»** ([reality-rotation.md](reality-rotation.md), [compromise.md](compromise.md))
  change the shortId and the passwords of the stopped ones too: a leaked secret does not come back.
- **A subscription with a stopped key** is left as it is by «🔄 Синхронизировать подписки с настройками» and when a server
  is added; the report says why. Closing a server takes its stopped keys as well. A paused subscription that has keys on
  this server only keeps them: «🔁 Доделать» moves it once it is back.
- **A block, a revoke and a delete** take the stopped ones along.
- **The counters**: the card of a relay shows the stopped keys next to the active ones, the dashboard and «Прокси» have a
  line for them. Broadcasts by protocol and «import your key again» reach the owner of a stopped key too.
- **The traffic statistics** go on reading the stopped keys: the last minute and a connection that outlives the stop are
  counted. AmneziaWG is the exception: its counter goes with the peer, so what moved between the last poll and the stop
  is lost.

## Who may and what is recorded

A superadmin pauses and resumes anybody, a moderator everybody but the staff.

`user_paused`, `user_resumed`, `key_bundle_paused`, `key_bundle_resumed`, `vpn_key_paused`, `vpn_key_resumed` — what was
asked; `access_suspended`, `access_resumed`, `access_suspend_reason_changed` — what came of it, one record a person with
the accesses and the reason.

## In the database

`vpn_keys` and `proxy_accesses`: `suspend_reason` and `suspended_at` — when the backend confirmed the stop; empty means
that it has not yet. `paused_at` and `paused_until` are in `vpn_keys`, `key_bundles` and `user_limits`: a person without a
row there has no limits. `traffic_hourly.owner_user_id` is whose traffic it was, also after the key is deleted.
`services/access_state.py` is the only place that decides and applies.
