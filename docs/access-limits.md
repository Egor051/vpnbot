# Access limits: the pause, the traffic quota, the term

An access can be stopped for a while and given back **as the same access**: the same link, UUID, password and
address. That is what the pause, the traffic quota and the end of a term do. A revoke is still for good.

🇷🇺 Русская версия: [access-limits.ru.md](access-limits.ru.md)

The person sees the reason and the day it is back, in the bot and in the app itself
([What the person sees](#what-the-person-sees)).

How many devices a person may have is a limit of its own: [devices.md](devices.md).

An admin sets and lifts all of it on the card of a person, a subscription or a key ([The buttons](#the-buttons)). Until
then nobody is paused or limited. One thing works by itself: **a key whose term has ended is switched off first and
revoked `KEY_EXPIRED_KEEP_DAYS` days later** ([The term](#the-term)).

## What stops an access

| # | Reason | What it stops | How it ends |
|---|---|---|---|
| 1 | the person is paused | every key, every subscription, SOCKS5 | by hand or at the time that was set |
| 2 | the person is out of traffic | the same | a new period, another quota, a reset count |
| 3 | the subscription is paused | its keys | by hand or at the time that was set |
| 4 | the key is paused | the key | by hand or at the time that was set |
| 5 | the term has ended | the key | a longer term |

Several can hold at once: the first one in this order is shown, and the access returns when none is left. While a
person is paused or out of traffic nothing new is issued to them either.

A stopped key has the status `suspended`. It is a status and not a mark next to `active` on purpose: whatever gives
access looks for exactly `active`, so a new place cannot forget to ask.

MTProto has no pause: an access that is there goes on, a new one is refused.

## The buttons

| Card | «⏸ Приостановить», «▶️ Возобновить» | «⏳ Срок» | «📊 Лимит трафика» |
|---|---|---|---|
| a person: «🛡 Админ-панель → 👥 Пользователи» | a superadmin; a moderator for everybody but the staff | a superadmin | a superadmin |
| their subscription or key: «Ключи пользователя» | a superadmin | a superadmin | — |

- **The pause** lasts until it is lifted, for 1, 7 or 30 days, or until a date: the access is back at the start of that
  day. «⏸ Изменить паузу» changes the end of the same pause. When something else holds the access after «▶️ Возобновить»,
  the card says what.
- **The term**: 7, 30 or 90 days more, a date (the access ends at the end of that day) or «Бессрочно». A button with days
  works once: a second press on the same message adds nothing. On the card of a person the days are added to the term of
  each of their keys and subscriptions, those without a term stay without one; when nothing has a term, everything gets it.
  A date and «Бессрочно» are for all of them at once. When one of the terms would go past the limit, none is changed. A key
  of a subscription has no term of its own: its card has «К подписке» in place of «⏳ Срок».
- **The traffic quota**: the period first, then 50, 100, 200, 500 GB or an amount of your own, to 0.1 GB. Only the choice
  of an amount changes the quota. «Обнулить расход» starts the count at zero, the period ends when it would have. A GB is
  1024³ bytes.

The code of the second factor is not asked for: it is about one person, the next press undoes it, and it is written to the
audit. When a server has not taken a change yet, the bot says so and repeats it within a minute.

## What the person sees

- **In place of the status**, in «🔑 Мои ключи» and on the card of a key and of a subscription, the reason and the day it
  is back: «⏸ закончился трафик, вернётся 1 января». It is the day the access is back by itself: with a pause until
  5 January on top of the quota, that is 5 January. No day: it does not come back by itself.
- **The quota**: «Лимит трафика: 12,3 из 100 ГБ, сброс 1 января» above the list of keys and in the personal cabinet. The
  use is rounded down: «100 из 100» means that nothing is left.
- **The app** that refreshes the subscription gets one entry instead of servers that do not work, and its name is the
  reason ([subscription.md](subscription.md#a-stopped-subscription)). When only some of the keys are stopped, the app
  gets the others, and the card names the stopped ones under «Состав».
- **The page of the subscription** in a browser shows the reason, the day, the traffic used and the term
  ([subscription.md](subscription.md#the-page-for-a-browser)).
- **«Прокси»** shows the reason in place of the login and the password, and offers no second SOCKS5.
- **Messages** come when 80 % of the quota is used and when all of it is, each once a period, and only the second one when
  both are passed at once; when the access, a subscription or a key is paused; when the access is back, by itself or by a
  button; when the term has changed. Nobody is told what they have done themselves, and nothing is said of the traffic
  during a pause. The texts are changed in «✏️ Тексты бота» ([user-texts.md](user-texts.md)). A restart of the bot loses the
  messages that have not gone out yet; the screens and the app go on showing the reason and the day.

The admin reads the same words on the cards of the person, their keys and their subscriptions. The language is the
reader's, in a subscription its owner's.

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

## The traffic quota

- It counts both directions of all of the person's keys together: Xray, Hysteria2 and AmneziaWG. SOCKS5 is not measured,
  but it stops with the rest when the quota runs out.
- The bytes are added in the same write as the hourly statistics, to the period in which the poll saw them. A deleted key
  leaves its traffic in the count, and so does the last minute before a stop.
- A key that goes between two polls takes nothing with it: what it has moved since the last one is counted before it is
  revoked or deleted, and before a stop removes the peer of AmneziaWG, whose counter goes with it. For Hysteria2 it is
  counted right after, in the background: a revoke does not wait for its API. An open connection can outlive its key, in
  Xray until it closes and in Hysteria2 [until it is ended](hysteria.md#an-open-session-after-a-revoke): it is counted on
  until its counter has stood still for two days, by when the core has closed a silent one, or the bot is restarted.
- With `XRAY_APPLY_MODE=restart` or `reload` every change of a key sets the counters of Xray back to zero: what the other
  keys have moved since the last poll is not counted.
- **Up to Xray v26.11.9 a download over VLESS TCP is counted when its connection closes.** The core hands TLS 1.3 inside
  XTLS Vision to the kernel and learns the amount at the end, so one long download can go far past the quota. Xray v26.12.22
  counts it as it goes ([updating the core](core-update.md)).
- It is checked once a minute, on the numbers of the last poll (`XRAY_STATS_INTERVAL`, `HYSTERIA2_STATS_INTERVAL`,
  `AWG_STATS_INTERVAL`): a person can use a little more than the quota.
- When one of these intervals is 0, or Hysteria2 is on without the secret of its Traffic Stats API, a quota cannot be set:
  nobody would count it. The refusal names the parameter.
- The most is 1 PiB.
- The app shows the use of the period and the quota by itself: the subscription gives them
  ([`Subscription-Userinfo`](subscription.md#response-headers)).

| Period | The count starts anew |
|---|---|
| `never` | never |
| `day` | at midnight |
| `week` | on Monday at midnight |
| `month` | on the 1st at midnight |
| `days30` | every 30 days from the date it was set, at midnight |

Midnight is the one of the bot's time zone ([timezone.md](timezone.md)). Another zone begins a new period only where it is
another date already. Another amount for the same period keeps what is used so far; another period starts at zero.

There is no automatic renewal: «no term and a monthly quota» is the same thing.

## The term

- The check runs every `KEY_EXPIRY_CHECK_INTERVAL` seconds. A key whose term has ended is switched off and its owner is
  told once; `KEY_EXPIRED_KEEP_DAYS` days after the term (30) it is revoked for good, without a second message. `0` —
  revoked at once, as before. `KEY_EXPIRY_CHECK_INTERVAL=0` closes nothing, as before.
- A term is set for a single key, for a whole subscription — one for all of its keys — or for everything a person has.
  «30 more days» count from the later of now and the present term. The longest is `KEY_MAX_TRIAL_DAYS` from now.
- A longer term brings the key back as it was, and the reminders start anew.

## What does not forget a stopped access

- **REALITY** and **«🚨 Компрометация»** ([reality-rotation.md](reality-rotation.md), [compromise.md](compromise.md))
  change the shortId and the passwords of the stopped ones too: a leaked secret does not come back.
- **A subscription with a stopped key** is left as it is by «🔄 Синхронизировать подписки с настройками» and when a server
  is added; the report says why. Closing a server takes its stopped keys as well. A paused subscription that has keys on
  this server only keeps them: «🔁 Доделать» moves it once it is back.
- **A block, a revoke and a delete** take the stopped ones along.
- **The counters**: the card of a relay shows the stopped keys next to the active ones, the dashboard and «Прокси» have a
  line for them. Broadcasts by protocol and «import your key again» reach the owner of a paused key, but not of an
  expired one.

## Who may and what is recorded

A superadmin pauses and resumes anybody, a moderator everybody but the staff. The quota and the term are the
superadmin's.

What was asked: `user_paused`, `user_resumed`, `key_bundle_paused`, `key_bundle_resumed`, `vpn_key_paused`,
`vpn_key_resumed`, `user_quota_set`, `user_quota_cleared`, `user_usage_reset`, `vpn_key_expiry_changed`,
`key_bundle_expiry_changed`, `user_expiry_changed`. What came of it: `access_suspended`, `access_resumed`,
`access_suspend_reason_changed`, one record a person with the accesses and the reason.

## In the database

`vpn_keys` and `proxy_accesses`: `suspend_reason` and `suspended_at` — when the backend confirmed the stop; empty means
that it has not yet. `paused_at` and `paused_until` are in `vpn_keys`, `key_bundles` and `user_limits`, which also holds the
quota: a person without a row has no limits. `traffic_hourly.owner_user_id` is whose traffic it was, also after the key is
deleted. `services/access_state.py` is the only place that decides and applies.
