# All-in-one subscription endpoint

A **separate process** (`python -m subscription_server`, unit
`deploy/vpn-bot-subscription.service`) that serves `GET /sub/{token}` — the subscription of an
all-in-one bundle: every child key of that bundle, as ordinary client links in base64 or
[in the format of the app](#the-formats) that asks, and [a page](#the-page-for-a-browser) for a browser. It is **disabled by default**
(`SUBSCRIPTION_ENABLED=false`, in which case every request
is answered with `404` and users see nothing about bundles); a superadmin
[switches it on from the bot](#switching-it-on-and-off-from-the-bot). Its only other route,
[`POST /relay/ssh-probe`](#relay-ssh-probe-post-relayssh-probe), answers the relays of the
admin panel and nobody else.

Canonical references live where every other feature's do:

- **Environment variables** → [Configuration → All-in-One Subscription](configuration.md#all-in-one-subscription).
- **Bundle semantics** (composition, revoke, delete) → the same section.

## How it works

1. A client fetches `https://<host>:<public-port>/sub/<token>`; the token is the bundle's
   secret (`key_bundles.token`, 256 bits, URL-safe) and is the **only** credential.
2. The endpoint reads `vpn.db` **read-only, live, through the ordinary repositories** — no
   cache. A revoke, a token rotation or a delete therefore takes effect on the very next fetch,
   with no restart, and the endpoint keeps serving while `vpn-bot.service` is down.
3. Every ACTIVE child of an ACTIVE bundle is described by the **same code the single-key
   config view uses** (`services/client_nodes.py`: where to connect, as whom and how). The answer
   is written from those descriptions: the links joined by newlines and base64-encoded, or
   [another format](#the-formats). Nothing else can ride the subscription: AWG and the SOCKS5/MTProto proxies are excluded from
   the bundle composition, so a row of any other type fails the render rather than being skipped.
4. The links are ordered and named by the bundle's **kind** — see
   [Two kinds of all-in-one](#two-kinds-of-all-in-one) below. The order comes from
   `services.key_bundles.subscription_sort_key()` (derived from the composition seam, *not*
   from the children's `id`, so a bundle created before the seam's order last changed is still
   served in the current one): **every direct child first, then every relay child**, each group
   in the composition order. An **extended** bundle appends a preference mark to each entry's
   display name after an underscore:

   | Order | Member | Mark |
   |---|---|---|
   | 1 | VLESS TCP | 🟢 |
   | 2 | Hysteria2 | 🟢 |
   | 3 | VLESS XHTTP `base` | 🟡 |
   | 4 | VLESS XHTTP `multi` | 🟠 |
   | 5 | VLESS XHTTP `antisib` | 🔴 |

   A **basic** bundle has no marks: its members are named like standalone keys, with the
   server flag, and the Hysteria2 entry also ends with `(alt.)` right after the flag, no
   separator (`hy2_x7k2p_🇫🇮(alt.)`). The name rides the link's `#fragment` **only** — the
   stored `email_label` (Xray's client email, the hy2 auth id) is untouched, so
   reconciliation, traffic stats and anomaly detection keep matching on it. The bot explains
   the colours on an extended subscription's own screens (and only there); the same order is
   what «Состав» lists.
5. **spiderX (`spx`) of the VLESS children can rotate.** With `XRAY_SPIDER_X_ROTATION_HOURS=0`
   (the default) each child carries its stored per-key `spx`, exactly as its single-key link
   does. With a value `> 0` and a non-empty `XRAY_SPIDER_X_POOL`, each child's `spx` walks the
   pool, one entry per period, switching at a per-key second; the renderer reads the clock
   **once per response**. Nothing is written back — the value is a pure function of the key
   UUID, the pool, the period and the time, so the bot's «Config» screen for the same child
   (reachable from the admin's view of a user's keys) shows the same value at the same
   second. Hysteria2 links and the response headers are unchanged. Algorithm and rules:
   [Configuration → spiderX rotation](configuration.md#xray-vless-reality).

### Two kinds of all-in-one

A bundle is made from a **template** ([key-templates.md](key-templates.md)), chosen in the create
wizard (a screen after the AmneziaWG notice that describes each) and recorded in
`key_bundles.template_id`. The template's style is the bundle's kind, stored in `key_bundles.kind`.
A user cannot change either afterwards; the superadmin moves subscriptions between templates.

Two templates are there from the start, «Базовая» (basic) and «Расширенная» (extended). As long as
their members are not changed, their bundles are served exactly as described here. A changed one, or
an admin's own, sets the members, their order and their display names; the endpoint reads it (and
the placeholders) in the same pass as the bundle.

| | basic | extended |
|---|---|---|
| Members | VLESS TCP, Hysteria2 | VLESS TCP, Hysteria2, VLESS XHTTP `base` / `multi` / `antisib` |
| Per relay (enabled and handed out in subscriptions) | + the same 2 → **4** with one relay, **6** with two | + the same 5 → **10** with one relay, **15** with two |
| Entry name | `<label>_[<relay label>]<SERVER_FLAG_EMOJI>`, Hysteria2 + `(alt.)` | `<label>_[<relay label>]<mark>` |
| Mark legend («⚠️ Кружок в конце названия…») | never shown | on the bundle's screens |

- Every bundle that existed before the kind was introduced (schema v37) is **extended** and is
  served exactly as before: same members, same `<label>_<mark>` names, main host.
- A **relay member** ([docs/relay.md](relay.md)) is the same protocol member as its direct
  twin — same create path, same label prefix — so in an extended bundle it carries the
  **twin's mark**: `xray_http_multi_ab12c_🇷🇺➜🟠` (relay label `🇷🇺➜`).
- Members are provisioned for every server that is handed out in subscriptions
  ([servers.md](servers.md)), relays being **enabled** too, in groups ordered by the relay's `id`: all
  direct members, then those through relay #1, then relay #2, … A new relay is created **out of**
  subscriptions; its page in «🖥 Серверы» switches it on and offers to add its members to the active
  ones.
- The endpoint reads the `relays` table on every request, so a relay's host or label changed in
  the panel is served on the next fetch with no restart.
- A relay member whose relay is switched off or deleted is **skipped** with a `WARNING` in the
  log and the rest of the subscription is served (`200`). This is the one deliberate exception to
  "a child that cannot render fails the whole response": switching a relay off is an operator
  decision, not a corrupt row. A bundle left with nothing to serve is still the usual `404`.

#### Servers a subscription does not show

A server can be out of subscriptions, hidden in some templates, or have a protocol switched off — its
page in «🖥 Серверы» ([servers.md](servers.md)).

- It is **only a render filter** in the endpoint: keys, Xray clients, bundle rows and accounts do
  not change, so a switch is instant and reversible — a client gets the new list on its next
  subscription update.
- The bot refuses a switch that would leave the subscriptions of a template with nothing. If it
  happens anyway (a relay was switched off or deleted — never refused), the endpoint serves what is
  hidden as well and logs a `WARNING … (fail-open)`: showing a hidden server beats serving an empty
  subscription (`404`).
- The subscription's card in the bot lists under «Состав» exactly what the endpoint serves: the
  same function decides for both (`services.key_bundles.served_children`), so the card does
  not list the keys of a hidden server (and lists them again once it is shown); when nothing is served it says so. Its traffic figures («Из них через ключи этой
  подписки», «По протоколам») still count every child — that is what was really used. «Конфиг» hands out the
  sub-URL (and its QR) only, never a key of its own.

A standalone key's link is named `<label>_[<relay label>]<SERVER_FLAG_EMOJI>` everywhere the
bot shows it (config screen, QR, create wizard) — `xray_tcp_ab12c_🇫🇮`, `hy2_x7k2p_relay🇫🇮`
(`relay` is the default relay label; it is set per relay in the admin panel and may hold emoji,
e.g. `🇷🇺➜` → `hy2_x7k2p_🇷🇺➜🇫🇮`). The relay label is followed by the flag/mark directly — no
`_` is added after it, so a separator, if wanted, is part of the label (`relay_`).

### Bringing existing bundles in line

A bundle keeps the composition it was created with: turning a protocol on or off does not change
existing bundles by itself (one server's members are added on its page in «🖥 Серверы»,
[servers.md](servers.md)). The superadmin brings them in
line from the admin panel → «🧩 Протоколы и маршрутизация» → **«🔗 All-in-One»** (while the endpoint is off the section only offers
to [switch it on](#switching-it-on-and-off-from-the-bot)):

- **«🔄 Синхронизировать подписки с настройками»** — every active bundle gets the composition its
  own [template](key-templates.md) would give a new bundle right now: missing members are created
  (e.g. the keys of a protocol switched on after the subscriptions were issued), and children the
  composition no longer holds are **deleted** (backend client, DB row, traffic archived to the
  deleted-key totals, audit — the same path as deleting a key).

Moving the subscriptions of one template to another (for instance every «Расширенная» to
«Базовая») is «🧩 Шаблоны» → the template's card → «↪️ Перенести подписки»
([key-templates.md](key-templates.md#a-change-of-a-template-in-use)).

The run starts with a **dry run** over every active bundle — «bundles N, keys to create X, to
delete Y», plus the bundles that will be skipped and why — and changes nothing until confirmed. When
keys are to be deleted, «⚠️ Ключи пропадут из подписок» lists the servers and the protocols, each
with the number of subscriptions that lose it.
The run then goes bundle by bundle in the background, editing a progress message at most once
every 3 s; one bundle's error does not stop the rest, and the final report lists what changed,
what was skipped (with the reason) and what failed.

Rules for each bundle:

- **The subscription token never changes** — users keep their link; the client picks up the new
  set on its next refresh.
- The target is exactly what bundle creation would provision now (the same composition seam and
  the same «backend switched off → member not included» filter). Missing members are created for
  the bundle's owner with its note, the children's shared `expires_at` and the existing VLESS
  fingerprint; children outside the target are deleted. That includes the members of a relay
  that is **switched off or not handed out in subscriptions** at the time of the run — check the plan before
  confirming if a relay is only paused.
- Creates go first; if one fails, what was created in this run is rolled back and the bundle is
  left unchanged. Deletes go next; if one fails the bundle is left part-way and **running the
  operation again finishes it** — including a child a failed rollback left `delete_failed`. The kind is changed last. A bundle already in shape is left
  alone, so a repeat run is a no-op.
- A bundle is **skipped untouched** when anything is unusual: two active children in one member
  slot, children with different expiry dates, a member child that is not active (e.g. revoked on
  its own), a child that is stopped for now ([access-limits.md](access-limits.md): a pause, the traffic
  quota, the term), no active child at all, or a degraded backend the change would touch. Only
  `active` bundles are processed.
- Every VLESS key created or deleted is one Xray config apply (with `XRAY_APPLY_MODE=restart`,
  one Xray restart), exactly like creating or deleting a standalone key.
- **Stopping the bot mid-run** (restart, deploy) lets the run finish the bundle it is on and
  stops it before the database closes (up to 60 s). The run is stored, and the restarted bot
  continues it in the same message.

### The formats

Every app has the same address. The endpoint chooses the format by the beginning of the `User-Agent`, whatever its case:

| `User-Agent` | What the app gets |
|---|---|
| a browser: begins with `Mozilla/`, and `text/html` is in `Accept` | [the page of the subscription](#the-page-for-a-browser) |
| `flclash`, `mihomo`, `koala-clash`, `prizrak-box`, `flowvy`, `clash-verge`, `clash-nyanpasu`, `clashx meta`, `clash-meta`, `clash.meta`, `clashmeta` | a config of Mihomo (YAML) |
| `stash` | the same without the XHTTP keys |
| `sfa`, `sfw`, `sfl`, `sfi`, `sfm`, `sft`, `sing-box`, `singbox` — the official apps of sing-box | a profile of sing-box (JSON), for version 1.12 and newer |
| `happ`, `incy`, when the template of the subscription has [«⚡️ Авто»](#configs-of-xray-auto) on | configs of Xray (JSON) |
| any other, v2RayTun among them, and Happ and INCY without «⚡️ Авто» | the links in base64, as before |

Panels count Karing among the sing-box apps too, but here it stays on base64: in the format of sing-box it would lose the
XHTTP keys.

The address can name the format as well: `/sub/<token>/mihomo`, `/sub/<token>/singbox`, `/sub/<token>/xray`,
`/sub/<token>/base64`. That is for an app that calls itself something else. The device limit, the reason instead of the
servers and the empty `404` are the same there.

**What is in a config of Mihomo and sing-box:**

- The same keys, with the same names and in the same order. A name that repeats gets a number: such an app refuses a
  config with two equal names.
- The group «VPN», which the person chooses a server in, and the group «Авто» ("Auto" in English), which measures the
  servers every 5 minutes and takes the fastest one that answered. «Авто» is the first in «VPN», so an app that has just
  been installed connects with nothing chosen. With one key there is no «Авто».
- The home network (`192.168.0.0/16` and the other private addresses) goes past the VPN, everything else goes through it.
  **There are no [routing rules](routing.md) here:** Russian sites open through the VPN as well.
- For sing-box it is the whole profile: the tunnel, DNS through the VPN, and IPv4 only, because the servers let no IPv6
  out. On iOS, macOS and tvOS the tunnel has an IPv6 address too: without it the system would let IPv6 past the VPN. For
  Mihomo the app itself adds the tunnel and the DNS.
- Xray 26.9.9 and newer accepts over REALITY only a client with the X25519MLKEM768 key exchange. Mihomo does it when the
  config says so, therefore `support-x25519mlkem768: true` always stands there. Older versions of Xray do not mind.

**What a format does not have:**

| | Mihomo | Stash | sing-box |
|---|---|---|---|
| VLESS TCP and Hysteria2 | yes | yes | yes |
| VLESS XHTTP | yes, with every setting of a [key type](key-types.md#the-settings) | no | no |
| `spiderX` | no | no | no |

The [configs of Xray](#configs-of-xray-auto) have all of it. The exception is Hysteria2 with `HYSTERIA2_INSECURE=true`: the
newer core cannot be told to leave a certificate unchecked.

A key the format does not have is left out. When all of them are, the app gets one entry, as in
[a stopped subscription](#a-stopped-subscription): its name advises another app.

`services/client_nodes.py` writes a key in every format; `subscription_server/formats.py` chooses the format and writes
what stands around the keys. `subscription_server/xray_config.py` puts the configs of Xray together. In the job `setup-e2e`
the real `mihomo -t`, `sing-box check` and `xray run -test` read these documents, and a request goes through every key
(`tests/e2e/check_apps.py`).

### Configs of Xray: “Auto”

A superadmin switches «⚡️ Авто» ("Auto" in English) on in the template of a subscription: the template's card → «⚡️ Авто»
([key-templates.md](key-templates.md#auto)). **After the deploy every template has it off.** While it is on, Happ and INCY
get an array of ready configs of Xray instead of the links: «⚡️ Авто» first, then every key in a config of its own, with the
same names and in the same order. At `/sub/<token>/xray` the array is always given. It has 200 keys at most: when the
subscription has more, Happ and INCY get the links, and `/xray` the first 200.

**How «⚡️ Авто» works:**

- It holds the keys VLESS TCP and VLESS XHTTP · Base, the factory ones and those of own types built on them: one from every
  server of the subscription first, then a second one of each, eight at most. With fewer than two there is nothing to choose
  from, and Happ and INCY get the usual links.
- The core checks all of these servers every 30 seconds and takes the one that answers fastest. Before the first check it
  is the first in the list.
- The core leaves a server that stops answering by itself. On the test bench the connection was back in 29–43 seconds. For
  about half a minute more, new sites opened with a delay of 4 seconds: the core does not give up its old connection to the
  DNS at once.
- A check goes over HTTP and takes 0.8 KB, which is up to 3 MB a day for each key in «Авто». It counts as the person's
  traffic and against their [quota](access-limits.md#the-traffic-quota).
- For the server every check is a new connection and a line in the log of Xray, up to 16 a minute for one person.
  «Онлайн-клиентов» ("Online clients") in the monitoring counts keys, so such a person is there once for each key in
  «Авто».
- There is no Hysteria2 in «Авто»: a core older than Xray 26 refuses the whole config because of one such key. Hysteria2
  has an entry of its own, but only an app with Xray 26 or newer connects through it.

**What else is in every config:**

- The ports `127.0.0.1:10808` (SOCKS5) and `127.0.0.1:10809` (HTTP), which both apps expect.
- The [routing rules](routing.md) of the subscription: which sites go directly, which through the VPN and which do not open,
  and which DNS is asked about them. Happ and INCY hand the config to the core as it is and do not apply the rules of the
  `routing` header to it. The header itself is still sent: by it the app downloads the geo files. A profile that cannot be
  sent in the header does not get into the configs either.
- Let the DNS for the sites that go through the VPN be a DoH with a name, as it is in the ready profile: INCY sends the
  queries to a DNS written as an address past the VPN. There is no FakeDNS in the configs. The check `IPIfNonMatch` is
  written as `IPOnDemand` with the same meaning: all the lists of sites first, then the addresses.
- When the subscription has no rules, the home network goes past the VPN and everything else, the DNS too, through it.

The core looks a category like `geosite:category-ru` up in the geo files of the app. **When one of them is missing there, no
config starts**, so try rare categories of a profile on your own phone first. [Your own categories](geo-files.md#your-own-categories)
are written into the config entry by entry and wait for no files: up to 300 entries in all of them together, and a category
that no longer fits is left out. With rules it is worth having the bot [give out the geo files](geo-files.md) too: the
whole ones weigh 28 MB, and INCY does not cut them down itself for ready configs.

### The page for a browser

The address of a subscription opened in a browser shows its page: the name, the state, the traffic used, the term,
buttons of the apps, a QR code, and the address itself, which one tap selects. When the subscription is
[stopped](#a-stopped-subscription), the reason and the day it is back stand there. The numbers are the ones of the bot,
the language is the owner's of the subscription.

- The apps get their servers as before. An address that ends with a [format](#the-formats) gives that format to a browser too.
- The buttons add the subscription to Happ, INCY, v2RayTun, Streisand, Hiddify, Stash, Clash and sing-box, if the app is
  installed on this device. With a [device limit](devices.md) Happ, INCY and v2RayTun are left: the others do not say which
  device they are on, and would get a reason instead of servers.
- **The page has no link of a single key.** A browser sends no HWID, and with them it would be a way around the device limit.
  The page takes no place, and it opens when no place is left.
- The page loads nothing and runs nothing, its `Content-Security-Policy` forbids it. It stays in no cache (`no-store`), gives
  its address to no other site (`no-referrer`) and is closed to search engines (`noindex`).
- The address on the page is the one the person came by, when it is a name of the bot's and in the certificate, for example that
  of an [internal relay](failover.md#subscriptions-for-russia). Else the main one.
- An unknown, a revoked and a deleted subscription answer a browser with the empty `404` too. While the subscriptions have no
  public port, there is no page.

### The support, an announcement and the link to the page

«🔗 All-in-One» → «💬 Поддержка и объявление» (superadmin only) says what an app shows next to the subscription. **Nothing is
set after the deploy, and the apps see what they saw before.**

| What | Header | What a person sees in the app |
|---|---|---|
| The support link: an address `https://…` or a Telegram name (`@name`) | `support-url` | a button that opens it |
| The announcement: up to 200 characters and 5 lines, without formatting | `announce`, as `base64:` | a text next to the subscription |
| The link to the page: on or off | `profile-web-page-url` | a button that opens [the page of the subscription](#the-page-for-a-browser) |

- The headers go to every app. Happ, INCY and a few others show them, the rest pass over them.
- The endpoint reads the setting at every request (`schema_meta`, key `subscription_info`), nothing has to be restarted. A
  person sees a change when their app updates the subscription.
- While the subscription is stopped or the device has no place, `announce` is the reason, not the announcement.
- The support and the announcement are on the page as well, and the page opens without the link in the app too.
- No TOTP code is asked: these are words for the people, as [the texts of the bot](user-texts.md) are. Every change goes to the audit.

### Fail-closed behaviour

Every rejection is the **same empty `404`** — unknown token, unknown format in the address, revoked bundle, deleted bundle, a
bundle with no active children (a [stopped one](#a-stopped-subscription) is the exception), a malformed child row, an unreadable database, and the feature
flag being off. (A relay member whose relay is off is skipped, not fatal — see above.) A caller therefore cannot tell a token that never existed from one that was
revoked, and never receives a partial configuration. The endpoint **never** emits a `5xx`: an
unexpected fault is caught and answered with the same `404`, so no traceback reaches the
internet. Any other path or method gets that same empty `404` too (no `405`, no `Allow`), and no
response names the server software (the `Server` header is dropped); only a request too malformed
to route is answered by aiohttp's HTTP parser with its own `400`. The one other status is `429` (with `Retry-After`, the seconds left in the current
window) from the per-client rate limit, which is applied **before the token is looked at** — so a
throttled request cannot reveal whether the token exists either. The limit is a fixed window:
`SUBSCRIPTION_RATE_LIMIT_BURST` requests per `SUBSCRIPTION_RATE_LIMIT_SECONDS` per client, where
the client is the peer address (a whole NAT shares one bucket, which is why the burst is not 1) —
for an IPv6 peer its **/64**: an IPv6 host normally holds a whole /64 and picks source addresses in
it at will, so a bucket per address would be no limit at all (an IPv4-mapped peer counts as its IPv4
address). A peer inside the source IPs of a relay ([failover.md](failover.md)) is limited per
**token hash** instead, since every client behind it shares its address — see
[relay.md](relay.md#clients-who-come-through-a-relay). The tokens
that resolve to nothing through a relay spend its budget, each has its own,
`SUBSCRIPTION_HUB_MISS_PER_MINUTE` misses a minute: while it is spent, a token of no active
subscription gets `429` instead of a lookup, the subscriptions themselves are not affected (one issued
within the last 10 seconds may have to ask again). A refusal never extends the window, and it is logged at `WARNING` with the
bucket only.

### A stopped subscription

The bundle is active, but all of its keys are stopped: a pause, the traffic quota or the term
([access-limits.md](access-limits.md)). On a `404` the app would keep the servers it has, and they do not work. So the
answer is a `200` with one entry instead of the servers, and its name is the reason:

```
vless://00000000-0000-0000-0000-000000000000@192.0.2.1:1?encryption=none&security=none&type=tcp#⏸ Закончился трафик, вернётся 1 января
```

- The text is percent-encoded, as in any link, and repeated in the `announce` header. The language is the owner's, the
  time zone [the bot's](timezone.md).
- In the [formats](#the-formats) of Mihomo and sing-box and at `/xray` it is the same entry: a server at the same address,
  called what the reason is. Happ and INCY get it as a link, even when the template has «⚡️ Авто» on.
- `192.0.2.1` is a documentation address (RFC 5737): nobody has it. Not `127.0.0.1` or `0.0.0.0`: on a phone a local
  proxy may listen there.
- `Profile-Update-Interval` becomes `1`: the app asks every hour, so the servers are back in it soon after the access is.
- There is one reason for the whole subscription, the widest one of its keys, and the day is when the first of them is
  back. When its keys were paused one by one, that is «подписка приостановлена».
- When only some of the keys are stopped, the others are served as always.
- A revoked, a deleted and an unknown subscription answer the same empty `404` as before: only whoever has the token of
  an active one sees a reason.

### A device without a place

With a [device limit](devices.md) a new device beyond it, and an app that sends no HWID, get the same answer: one entry
whose name is the reason. The endpoint writes the devices into `data/subscription.db`, also without a limit; `vpn.db` stays
read-only for it. When that file cannot be used, the subscription is served.

### Response headers

| Header | Value |
|---|---|
| `Content-Type` | `text/plain`; `application/yaml` for Mihomo, `application/json` for sing-box and the configs of Xray. |
| `Content-Disposition` | Mihomo only: the bundle's label as a file name, which is what Clash apps call the profile. |
| `Profile-Title` | The bundle's own label (`bundle_XXXXX`); `base64:`-wrapped only if a hand-edited label is not ASCII. |
| `Profile-Update-Interval` | `SUBSCRIPTION_UPDATE_INTERVAL_HOURS` (hours); `1` while the answer is a reason instead of servers. |
| `Subscription-Userinfo` | `upload=`/`download=` are the subscription owner's traffic of **all time, deleted keys included** — the number the bot shows as «Трафик за всё время» in the personal cabinet, on the admin's user card and on the subscription's own screen, off the same query (`repositories/traffic_scope.py`). Deleted keys count because a client app's counter reads as "what this account has used", and deleting a key must not walk it backwards. Omitted when nothing was ever measured for that owner (a measured zero IS reported). `expire=` comes from the children's shared `expires_at` as unix seconds (omitted when the bundle has no expiry). The header itself is omitted when neither is available. For an owner with a [traffic quota](access-limits.md#the-traffic-quota) `upload=`/`download=` are the use of the current period, and `total=` is the quota in bytes. |
| `announce` | The reason, as `base64:`, when the subscription is [stopped](#a-stopped-subscription), [the device has no place](#a-device-without-a-place) or the app's [format](#the-formats) has none of the keys. At any other time the [announcement](#the-support-an-announcement-and-the-link-to-the-page), if there is one. |
| `support-url`, `profile-web-page-url` | The support link and the address of [the page](#the-page-for-a-browser), if the superadmin has [set them](#the-support-an-announcement-and-the-link-to-the-page). |
| `x-hwid-active` | `true`, only when the device has no place. |
| `Cache-Control` | `no-store` — the body is a live credential set. |
| `fallback-url` | The second address of this very subscription, when there is one: through an internal relay (`https://<relay's name>:<port>/sub/…`, [failover.md](failover.md#subscriptions-for-russia)), else through the first spare server when «🧭 Адрес подписки через запасной сервер» is on. An address outside the certificate is not given ([certificate.md](certificate.md#which-address-may-be-given-to-clients)). A [format](#the-formats) at the end of the address is kept. Happ reads the header only with a Provider ID, so the first one is also shown on the «Конфиг» screen. |
| `routing` | The routing rules, in the form of the app that asks (by its `User-Agent`): Happ, INCY and, when switched on, v2rayTun. Off by default, never sent to an unknown app ([routing.md](routing.md)). The [configs of Xray](#configs-of-xray-auto) have the same rules inside as well. |

`total=` is emitted **only with a traffic quota**: without one any value there would be invented, and
clients read a fabricated quota as a hard limit.

### Logging

The token is a working credential, so it is never logged: aiohttp's access log (which prints the
request line, token included) is switched off in the runner, and every log line refers to a
bundle by `bundle_id` plus a 12-hex-character SHA-256 fingerprint of the token. A throttled
request carries neither: the `429` is decided before the token is read, and its `WARNING` line
names only the limiter bucket (16 hex characters of a SHA-256 of the peer address, its /64 for IPv6) and the limit
that was hit — enough to see the refusal in `journalctl` and nothing that identifies a token.

### Geo files (`GET /geo/<secret>/<file>`)

The small `geoip.dat` and `geosite.dat` for the routing rules, when the bot gives them out
([geo-files.md](geo-files.md)). The address has no subscription token. A wrong secret or name gets the same
empty `404`. The limit is its own: 60 requests in 10 minutes from an address, 1200 through one relay. The secret
never gets into the log. A stop of the server waits at most 5 seconds for a file that is still being sent.

### Relay ssh-probe (`POST /relay/ssh-probe`)

A relay's `vpn-relay-apply` calls it after it installed an input filter that is not confirmed yet,
so that a relay deploy needs no ssh session ([docs/relay.md](relay.md#main-confirms-the-filter-post-relayssh-probe)).
What the endpoint does, in this order:

1. **Rate limit**, keyed by the peer address, before anything else — so a `429` cannot tell a
   relay from anyone: 6 requests per 60 s, always on, its own bucket (independent of
   `SUBSCRIPTION_RATE_LIMIT_*`, which may be `0`), because every accepted probe opens
   connections.
2. **Who asks.** The peer (an IPv4-mapped IPv6 peer is unwrapped; any other IPv6, loopback,
   link-local, multicast or reserved address is nobody) must be inside the source IPs of an
   **enabled** relay of the `relays` table, read live like everything else here. Otherwise — and
   while `SUBSCRIPTION_ENABLED=false`, and on an unreadable database or any internal fault — the
   same empty `404` as every refusal of this server. `X-Forwarded-For` and the like are never
   read: there is no proxy in this stack.
3. **What it asks.** The body must be a JSON array of 1–4 distinct integers in 1..65535
   (`[22]`, `[22,2222]`); anything else — more than 4, 0, a string, a duplicate, not JSON, more
   than the 4 KiB body cap — is an empty `400`. Judged only after step 2, so a stranger learns
   nothing from it.
4. **The probe.** A TCP connect to **the peer's own address** — no address is ever taken from the
   request — on each port, concurrently, 5 s each; nothing is sent. The answer is
   `200 application/json`, `Cache-Control: no-store`: `{"22":"ok","2222":"fail"}`.

It logs one `INFO` line per probe — `relay ssh-probe: relay ru1 — tcp 22 ok` — the relay's name
and the verdicts, never the address; a refused stranger is a `DEBUG` line with the limiter bucket
only, a throttled one a `WARNING` with the bucket.

## Bot UI

Everything below appears **only while `SUBSCRIPTION_ENABLED=true`**. With the flag off users see
nothing of the feature: no option in «Create key», no group in «My
keys», and a `bundle:*` callback that arrives anyway (replayed, or hand-typed) is refused by a
guard before any service is reached; a superadmin sees one screen, «🔗 All-in-One», with
[«✅ Включить подписку»](#switching-it-on-and-off-from-the-bot). There is **no new button in the main menu**.

| Where | What |
|---|---|
| **Create key** | An «All-in-One» option next to VLESS / AmneziaWG / Hysteria2. After the AmneziaWG notice it asks for the **template** (each described, in the user's language), then reuses the ordinary create wizard (note → expiry → confirm). The result screen lists what the bundle actually contains and names any protocol left out because its backend is off. Admins create a bundle through this same wizard; the admin «issue a key to a user» flow has no all-in-one option. |
| **My keys** | An ordinary entry in the list, sorted by creation date among the keys and numbered from the same running count as them. A superadmin's «Ключи пользователя» lists a person's subscriptions the same way, for [the pause and the term](access-limits.md#the-buttons). |
| **Bundle card** | The same five actions a key card has — Config · Stats · Revoke · Note · Delete — plus a line saying AmneziaWG is issued as a **separate key**. A stopped subscription has the reason and the day it is back in place of the status; a stopped key of one that works is named under «Состав». With a [device limit](devices.md#the-screens) «📱 Устройства: 2 из 3» leads to the person's devices. |
| **Admin panel → «🧩 Протоколы» → «🔗 All-in-One»** | Superadmin only: the templates and the bulk sync of [Bringing existing bundles in line](#bringing-existing-bundles-in-line), [the support and the announcement](#the-support-an-announcement-and-the-link-to-the-page). |

- **Config** shows `https://<host>[:<port>]/sub/<token>`. The host is **not a setting of its
  own**: it is `HYSTERIA2_SNI` (falling back to `HYSTERIA2_HOST`), because the endpoint
  terminates TLS with a copy of the certificate that domain already has — so the URL, the
  certificate and the hy2 links stay on one domain by construction. The port is
  `SUBSCRIPTION_PUBLIC_PORT`; with it at `0` (loopback-only) the screen says the endpoint is
  not published instead of showing an unreachable link. The URL is a tap-to-copy `<code>`
  block, and its QR code comes next. The token reaches the chat and nothing else: no log line
  formats it. Opened in a browser, the URL shows [the page of the subscription](#the-page-for-a-browser).
- **Stats** start with the owner's «Трафик за всё время»: the number the client app shows beside
  this subscription ([response headers](#response-headers)), in the same units (GB from 1 GB on).
  Below it, «Из них через ключи этой подписки»: the bundle total **plus a per-protocol split**
  (VLESS, Hysteria2). An admin who opens someone's subscription sees its owner's traffic. The numbers
  come from two different sources — Xray's stats API and the Hysteria2 trafficStats endpoint —
  either of which can be unavailable on its own, so the split is what makes a gap (or a spike)
  attributable. Per-key figures stay one tap away on each child key.
- **Revoke** confirms, then cascades to the children and rotates the token, so the URL the user
  already holds is dead. **Delete** confirms, then removes the children before the bundle row.
  **Note** reuses the per-key note wizard.

## The request limit behind a relay

Everybody who comes through a [relay](failover.md) is seen from one address, the relay's. For those addresses `SUBSCRIPTION_RATE_LIMIT_*` counts by token, not by address; for all
others by address, as always.

## Which host a subscription is fetched through

A subscription URL keeps the host it was imported with (`HYSTERIA2_SNI`, see
[`subscription_host`](#tls-termination)); after a domain change the old host's name leaves the
certificate at «Завершить», and such a subscription stops refreshing. So the endpoint counts,
per local day and per request `Host` (port dropped, lower-case; an IPv6 literal or junk is not
counted), the subscriptions it served — the token's log fingerprint (12 hex of SHA-256, never the
token), each once — in `$RUNTIME_DIRECTORY/hosts.json` (the unit's `RuntimeDirectory=`,
`/run/vpn-bot-subscription`, 0700, the bot's user), written atomically at most once a minute and
when the process stops (`subscription_server/hosts.py`). A 404 is never counted, and one
subscription is counted under at most 4 hosts a day (it is imported with one), so a token sent
with junk `Host` headers cannot take the day's 16 host slots from the real ones. The bot reads it
for the migration counter of «🌐 Смена домена» ([domain-change.md](domain-change.md)) and keeps
what it saw. The file is never larger than `HOSTS_FILE_MAX_BYTES` (`utils/hosts_file.py`, 4 MiB),
the same limit the bot reads it with: the oldest day is dropped first, and a day that alone would
not fit counts no new subscription (the last file written stays). Outside the unit (no
`RUNTIME_DIRECTORY`) nothing is counted.

## TLS termination

> **The certificate is managed from the bot now** ([certificate.md](certificate.md)): the files below
> are a reader of the registry of `vpn-bot-cert` (`subscription`, try-restart), laid out by
> `vpn-bot-cert deploy` — acme.sh's reloadcmd once the domain is adopted in «🔐 Сертификат и DNS».
> The hand-made `--install-cert` and the hook below are how a host not adopted yet works.

**The process terminates TLS itself** (`ssl_context` on the public port). There is no reverse
proxy in this stack and this PR does not introduce one — adding nginx just to forward a single
route would be a new privileged daemon, a new config surface and a new restart dependency for
one endpoint.

- **Public port** — `SUBSCRIPTION_PUBLIC_PORT` (`0` = off, in which case the endpoint is
  loopback-only). TCP/443 is held by Xray REALITY and TCP/8443 by MTProxy, so pick a free port
  (e.g. `2096`) and open it with the tracked rule (below).
- **Cleartext is impossible off-loopback**: a public port without both TLS values makes the
  process refuse to start (`Settings.validate_subscription_ready`), and the loopback bind host is
  validated to be a loopback address.
- **Idle connections are closed after 15 s** — before the first request as well as between two
  (`KEEPALIVE_TIMEOUT` in `subscription_server/__main__.py`; aiohttp's own default is an hour), so a
  client that sends nothing, or a header a byte at a time, cannot pile up connections against the
  1 GB host. A VPN client fetches one URL and goes.
- **Which key, read by whom** — the endpoint runs as the unprivileged **`vpn-bot`** user (same as
  `vpnbot-hy2-auth.service`) and reads a **group-readable copy of the already-issued Let's
  Encrypt material** for the server's domain — the same certificate `acme.sh` installs for
  Hysteria2, *not* `/etc/hysteria/key.pem` itself. Copying the key into a dedicated directory
  keeps the Hysteria2 material untouched and gives this process exactly one readable secret:

```bash
sudo install -d -o root -g root -m 0755 /etc/vpn-bot/tls
# Add a SECOND install target to the existing acme.sh --install-cert invocation
# (keep the hysteria one as-is) so renewals land here too, and point --reloadcmd
# at the fan-out hook deploy.sh installs, so every reader picks the new chain up:
sudo acme.sh --install-cert -d <DOMAIN> \
  --fullchain-file /etc/vpn-bot/tls/fullchain.pem \
  --key-file       /etc/vpn-bot/tls/privkey.pem \
  --reloadcmd      "/usr/local/sbin/acme-reload.sh"
```

The key is read **once at startup**, so a renewal is picked up by that restart. The unit needs no
`ReadOnlyPaths` for it: `ProtectSystem=strict` makes `/etc` read-only, not invisible, and the
file mode is what actually gates access.

`deploy/vpn-bot-acme-reload.sh` is the tracked form of that reload step. `scripts/deploy.sh`
installs it as **`/usr/local/sbin/acme-reload.sh`** — a host file of class `hook`
([host-state.md](host-state.md)) — which is the path acme.sh's stored `Le_ReloadCmd` names, so
acme.sh itself is never reconfigured. Before installing a changed copy, Phase 1 runs it with
`--dry-run` and stops the deploy if that does not exit 0. On every renewal the hook:

- re-asserts the ownership the readers need, exactly as the main server runs it: the directory
  `root:root 0755`, `fullchain.pem` and `privkey.pem` `root:vpn-bot 0640` (`cert.pem` is not
  touched — nothing reads it);
- hands Hysteria2 its own copy (`hysteria:hysteria`, `0644` / `0600`);
- reloads `nginx` (REALITY's self-steal target), restarts `hysteria-server` and
  **try-restarts** `vpn-bot-subscription` — a renewal never starts an endpoint you stopped.

Every step is attempted even if an earlier one failed (no `set -e`), and the hook exits 1 at the
end so the failure lands in the acme.sh log instead of leaving the other consumers on the old
chain. Dry-run it any time without waiting for a renewal:

```bash
sudo /usr/local/sbin/acme-reload.sh --dry-run
```

> **Check what acme.sh actually calls.** The hook used to be a hand-written script at that same
> path; the first deploy that carries the host-file registry replaces it (Phase 1 shows the diff
> first). A host whose `--reloadcmd` names something else is not covered by it:
>
> ```bash
> sudo grep -r Le_ReloadCmd /root/.acme.sh/*/
> ```
>
> If that is not `/usr/local/sbin/acme-reload.sh`, re-run the `--install-cert` command above (it
> rewrites the stored value) — before the next renewal, not after.

## Switching it on and off from the bot

«🛡 Админ-панель → 🧩 Протоколы и маршрутизация → 🔗 All-in-One». A superadmin only. It is a run of the wizard's mode
`subscription` ([wizard.md](wizard.md#-all-in-one-subscription), helper `vpn-bot-wizard-subscription`) in a unit of its
own; TOTP (`wizard_subscription`) under the plan of switching on and before switching off.

**«✅ Включить подписку»** starts a plan. Nothing changes until «✅ Применить», and all that is missing comes in one list:

| What | Where it comes from | When it is missing |
|---|---|---|
| The name of the links | `HYSTERIA2_SNI`, else `HYSTERIA2_HOST`; an address is not enough | install Hysteria2 in «⚙️ Модули протоколов» |
| The certificate | the one the bot manages ([certificate.md](certificate.md)): a good pair, not expired, for that name | «🔐 Сертификат и DNS» |
| The public port | `SUBSCRIPTION_PUBLIC_PORT`, when nobody else listens on it; else the first free one of 2096, 2083, 2087, 2053, 8447 that no other `*_PORT` of `.env` names | — |
| The inner port | `SUBSCRIPTION_BIND_PORT` (8445) is free | the plan names the program that has it |
| The new `.env` | the checkout's real `load_settings` (`config/settings_check.py`) | the plan says what it refuses |

A configured port that somebody else took is replaced, and the plan says so: subscriptions given out with the old port
have to be given out again. The plan also names the memory the process takes and what else the firewall gets, because
`vpn-bot-ufw-apply` always brings the whole set in order.

«✅ Применить»: a dead-man and a backup; the unit of this version; the certificate's files (`vpn-bot-cert deploy`); `.env`
(the flag, the port, the two TLS paths) and `/etc/vpn-bot/env/subscription.env`; the unit is enabled and started, both ports
listen; the firewall opens the public one; the bot restarts and polls; then a strict TLS handshake on the public port
(`vpn-bot-cert served`). Any step that fails puts back `.env`, the unit, its environment file, the firewall and the
bot; only the copy of the certificate stays, other readers may have it by then. The relays that carry main's ports take
this one ([failover.md](failover.md)). When the flag is on but there is no public port, the section has the same button.

**«⏹ Выключить подписку»** first says what stops working and for how many subscriptions: the apps cannot update them
(the keys they already have go on working), the bundles leave the bot's screens, the [geo files](#geo-files-get-geosecretfile)
are not served, and a relay's new input filter is [not confirmed by itself](#relay-ssh-probe-post-relayssh-probe). This screen is
the confirmation; only when the firewall would change more than this port, the plan names the rest and waits for
«✅ Применить». Then: the relays that
carry main's ports are told not to judge main by the subscription's port ([failover.md](failover.md)), the flag, the unit
stopped and disabled, the port closed, the bot restarted, and the relays drop the port. The port and the TLS paths stay in
`.env`, so the links given out work again after the next switch on.

## Go-live by hand (the deploy installs the unit)

The section above does all of this. The commands below are the reference, and the way for a host without the bot's
certificate registry.

`scripts/deploy.sh` installs `deploy/vpn-bot-subscription.service` and its env file
`/etc/vpn-bot/env/subscription.env` from `MANAGED_HOST_FILES` (`gate=SUBSCRIPTION`): while
`SUBSCRIPTION_ENABLED=true` it keeps both current, and the first time it starts the endpoint
itself (`enable=new`; a start that fails is disabled again with a WARNING and the deploy goes
on). With `SUBSCRIPTION_ENABLED=false` nothing is installed. Phase 1 also prints an
informational line telling you whether the unit is installed/active and whether the configured
ports are listening — it is never fatal, since a host that has not deployed the endpoint is a
normal state, and it tolerates a unit that is up but has not finished binding yet (see
[Start-to-bind delay](#start-to-bind-delay)).

**The deploy restarts it too.** Once the unit exists and is
active, `scripts/deploy.sh` Phase 2 **restarts it on every deploy**, so a change to
`subscription_server/`, `services/key_bundles.py` or the shared link formatters actually reaches
the running endpoint. There is no hand-restart step after a deploy. A unit that is absent, or
that was inactive when the deploy started, is not restarted; only the first install above
starts it. Details and the failure policy: [the
runbook](operations.md#the-deploy-restarts-the-sidecar-units-too).

**The order below is the order.** The TLS material must exist before the `.env` names it, and the
firewall rule before the port answers; a public port whose TLS pair is missing does not start at
all (next section), so putting the `.env` first would only buy a failed restart.

```bash
# 1. TLS copy — a group-readable copy of the domain's existing Let's Encrypt
#    material, installed by acme.sh (full command + --reloadcmd: section above).
sudo install -d -o root -g root -m 0755 /etc/vpn-bot/tls
sudo acme.sh --install-cert -d <domain> \
  --fullchain-file /etc/vpn-bot/tls/fullchain.pem \
  --key-file       /etc/vpn-bot/tls/privkey.pem \
  --reloadcmd      "/usr/local/sbin/acme-reload.sh"
ls -l /etc/vpn-bot/tls          # expect fullchain.pem + privkey.pem root:vpn-bot 0640 (set by the hook)

# 2. .env — the flag, the ports and the TLS pair, in one edit
#    SUBSCRIPTION_ENABLED=true
#    SUBSCRIPTION_BIND_HOST=127.0.0.1
#    SUBSCRIPTION_BIND_PORT=8445          # loopback, NOT 8443 (taken by xhttp/mtproxy)
#    SUBSCRIPTION_PUBLIC_PORT=2096        # empty or 0 keeps it loopback-only
#    SUBSCRIPTION_TLS_CERT=/etc/vpn-bot/tls/fullchain.pem
#    SUBSCRIPTION_TLS_KEY=/etc/vpn-bot/tls/privkey.pem

# 3. Firewall: nothing to type. SUBSCRIPTION_PUBLIC_PORT/tcp is a row of the UFW module
#    table (scripts/vpn-bot-ufw-apply, docs/host-state.md#the-firewall-ufw): the next
#    deploy opens it while SUBSCRIPTION_ENABLED=true and closes it once it is false.
#    Without a deploy:
sudo /usr/local/sbin/vpn-bot-ufw-apply apply

# 4. Deploy. While SUBSCRIPTION_ENABLED=true it installs the unit and its env file
#    /etc/vpn-bot/env/subscription.env (MANAGED_HOST_FILES, gate=SUBSCRIPTION) and starts
#    the endpoint the first time (enable=new); the bot restarts with the deploy and reads
#    the new .env. From here on every deploy keeps the unit current and restarts the
#    endpoint (see the paragraph above). Nothing to install by hand.
sudo bash /opt/vpn-service/scripts/redeploy.sh

# 5. Wait a few seconds. The endpoint imports the link renderers before it binds, so the
#    sockets do not exist right after the restart (see below).
sleep 10

# 6. Verify: sockets, then the journal
sudo ss -tlnp | grep -E '8445|2096'         # expect BOTH: loopback 8445 + public 2096
sudo journalctl -u vpn-bot-subscription -n 30 --no-pager
#    expect: "subscription endpoint listening on 127.0.0.1:8445 ..."
#        and "subscription endpoint listening on :2096 (HTTPS, cert=...)"

# 8. Smoke
curl -si http://127.0.0.1:8445/sub/definitely-not-a-real-token | head -1   # expect 404
curl -si https://<domain>:2096/sub/definitely-not-a-real-token | head -1   # expect 404 over TLS
#    then fetch a real bundle URL from the bot's «Config» screen — expect 200.
```

### A public port without a TLS pair is a refusal to start — by design

Setting `SUBSCRIPTION_PUBLIC_PORT` without **both** `SUBSCRIPTION_TLS_CERT` and
`SUBSCRIPTION_TLS_KEY` makes the process log `subscription endpoint refuses to start: ...` and
exit `1` (`Settings.validate_subscription_ready`, called from `subscription_server.config`).
The same one line, with no traceback, ends every other start the endpoint cannot make: a TLS pair
it cannot read (checked before the database is opened or any port is bound), a
`SUBSCRIPTION_PUBLIC_PORT` equal to `SUBSCRIPTION_BIND_PORT`, and a port another process holds.
Under `Restart=on-failure` systemd then retries every 5 s, and every attempt pays the import
of the [start-to-bind delay](#start-to-bind-delay) on the 1-vCPU host, until the configuration is
fixed — stop the unit while you fix it. **This is the feature, not a bug**: the response body is a
complete set of a user's client links, so the only alternative — binding the public port in
cleartext — is the one outcome that must not be reachable by editing `.env`. If the unit will not
come up after a `.env` change, read the journal before touching anything else; that line names
exactly which value is missing.

### Start-to-bind delay

The process needs **a few seconds** between `systemctl start` and holding its sockets: before
binding it imports `services.xray` and `bot.formatters` (the single source of truth for the
`vless://` and `hy2://` link formats, reused so subscription links stay byte-identical to the
per-key ones).

It used to be about 20 seconds: the same chain pulled in `aiogram`, nine tenths of the CPU time and
117 MB of memory (measured: 3.52 s of CPU and 170 MB with it, 0.36 s and 53 MB without). The
subscription has no use for it: the shared modules need `aiogram` only for type annotations and where a
keyboard is built, so that is where it is imported now. `tests/test_subscription_imports.py` keeps it
from coming back.

Practical consequences:

- After a restart, `ss` shows nothing on `8445`/`2096` for a few seconds. Wait it out before concluding
  anything is wrong — `journalctl -u vpn-bot-subscription` prints one `listening on ...` line per
  socket the moment each bind succeeds.
- `scripts/deploy.sh` re-checks the ports for up to `SUBSCRIPTION_BIND_WAIT` seconds (default
  `30`) while the unit is active, so a deploy that lands during a slow start does not report a
  false "NOT listening". It runs twice — in Phase 1, and again after the Phase 2 restart —
  through the same single implementation of that wait. The port check is informational either
  way and **never** fails a deploy; the only fatal case is the unit itself not coming back to
  `active` after a restart it was active before.
- The delay is startup-only. It costs nothing per request: `GET /sub/{token}` is served by an
  already-warm process.

Flipping `SUBSCRIPTION_ENABLED` by hand needs a restart of **both** units — `systemctl restart
vpn-bot-subscription vpn-bot` (the bot's switch does it): each process reads `.env` at startup, the endpoint for its routes
and the bot for its UI. The flag is a **live `.env` edit, never a commit**: the repository default
stays `false`. After an edit by hand the unit stays active either way («⏹ Выключить подписку» stops it) — with the flag off it keeps the
loopback socket and simply answers `404`, so its state does not flap with the feature flag — but
the **public listener is not started at all while the flag is off**, since a port that could only
ever answer `404` is attack surface with no function.
