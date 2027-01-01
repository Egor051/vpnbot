# Routing rules in the subscription

Russian version: [routing.ru.md](routing.ru.md).

**🛡 Админ-панель → 🧩 Протоколы и маршрутизация → 🔗 All-in-One → 🧭 Маршрутизация**, superadmins
only. Rules that say which sites the app opens direct, which through the VPN and which not at all.
The bot sends them with the subscription, in the `routing` response header. The keys and the body of
a subscription do not change.

**After the deploy the rules are off**: every subscription is answered, header by header, as before.

## What each app gets

The app is known by the start of its `User-Agent`.

| App | `routing` | Off |
|---|---|---|
| Happ (`Happ/…`) | `happ://routing/onadd/<base64 of the JSON>` | `happ://routing/off` |
| INCY (`INCY/…`) | `<base64 of the same JSON>` | `off` |
| v2rayTun (`v2raytun/…`) | `<base64 of an object of its own format>`, only when switched on (see [below](#v2raytun)) | no header |
| any other | no header | no header |

A [config of Mihomo and sing-box](subscription.md#the-formats) has no rules: everything but the home network goes
through the VPN there.

When the template of a subscription has [«⚡️ Авто»](subscription.md#configs-of-xray-auto) on, Happ and INCY get ready
configs of Xray and do not apply the rules of the header to them. So the same rules and DNS are written into the configs
too. The header is still sent: by it the app downloads the geo files.

The value is ASCII and never longer than 2048 bytes; a profile that would be longer cannot be saved.
Whatever is wrong with a profile, the person's keys are served: without the header, with a `WARNING`
in the journal of `vpn-bot-subscription`.

**`onadd` switches the profile on by itself and takes the place of the one a person set up
themselves.** The screen says so before «▶️ Включить».

## A profile

A profile is the JSON the apps themselves use. The bot keeps it as it came: an import followed by an
export gives the same object, with the fields the bot does not know. The apps know a profile by its
`Name`, so the name of a saved profile never changes; `LastUpdated` grows with every change, which
makes the apps load the geo files again. These weigh about 28 MB; the bot can give out small ones itself
([geo-files.md](geo-files.md)).

The starter is «RU без VPN»: Russian sites and addresses, the local network and the time servers
direct, the rest through the VPN. There can be up to 20 profiles, one of them is the default.

What can be changed:

* **✅ Напрямую / 🛡 Через VPN / ⛔ Блокировать**: sites (`example.com` with its subdomains,
  `full:www.example.com`, `keyword:…`, `regexp:…`, `geosite:category`) and addresses (`192.0.2.0/24`,
  `geoip:country`). The bot tells sites and addresses apart itself.
* **🔀 Порядок**: which of the three is checked first.
* **🌍 Всё остальное**: where the sites without a rule go.
* **🔎 Проверка по IP**: `AsIs`, `IPIfNonMatch` or `IPOnDemand`.
* **📡 DNS**: the server for the sites through the VPN and for the direct ones, FakeDNS.

Every change goes into an unsaved copy. «💾 Сохранить» shows «было → стало» and asks for the TOTP
code; when somebody changed the profile meanwhile, the difference with the present state is shown and
nothing is overwritten unseen.

### Import and export

«📥 Импорт» takes a `happ://routing/…` or `incy://routing/…` link, its base64 alone, or the JSON, as a
message or a file, and shows the rules in words. Imported into an existing profile it replaces
everything but the name. «📤 Экспорт» sends the link for Happ and the JSON file: try a profile on your
own phone before you switch the rules on.

### As text

«📝 Текстом» sends the profile as a message and a `.txt` file and takes either back:

```
маршрутизация: RU без VPN
версия: 3f9a1c0e
остальное: через VPN
порядок: блокировать, напрямую, через VPN
стратегия: IPIfNonMatch
fakedns: да
dns vpn: DoH https://dns.example.com/dns-query 192.0.2.1
dns напрямую: DoU 192.0.2.2
dns адреса: dns.example.com = 192.0.2.1
geoip: https://example.com/geoip.dat
geosite: https://example.com/geosite.dat

напрямую    | geosite:category-ru
напрямую    | geoip:ru
блокировать | ads.example.com
```

The words are read in Russian and in English. The lines with `|` are all the rules: one that is gone
is deleted. A field that is not there stays as it is, so do the fields the bot does not know: a
comment names them. The first line must be there, otherwise it is a part of a text. Every error is
listed with its line.

## Who gets which profile

* The default profile goes to every active subscription.
* A template can choose another profile or «🚫 Без правил»: the template's card → «🧭 Маршрутизация».
  A copy of a template and a subscription's own template keep the choice. When a chosen profile is
  deleted, the template takes the default one.
* A person has a switch on the card of their subscription, «🧭 Российские сайты напрямую» (or «Правила
  маршрутизации» when the profile does something else). The card says that the direct sites see the
  person's real IP.
* A single key has no subscription, so its card has «📋 Правила маршрутизации»: a link and a QR code
  with the default profile for Happ or INCY. The app does not update these rules by itself. AmneziaWG
  keys have no such button.

## Off

Off can be the whole feature, a template or one person's subscription. For one update period
(`SUBSCRIPTION_UPDATE_INTERVAL_HOURS`) and an hour more Happ and INCY get the command to switch their
routing off, then the header is gone. **The command also switches off the routing a person set up
themselves**; they can switch it on again in the app. An app that did not update the subscription in
that time keeps the rules it has. A subscription that never had rules gets no command.

## v2rayTun

Its documentation does not describe the fields of its routing. The bot builds them from the same
rules after an example of the app's export, and that is switched off: «v2rayTun: включить» in the
section. **Check it in the real app before you leave it on.** Safer: set the rules up in the app,
export them and send the export to «🧾 Свой экспорт v2rayTun» on the card of the profile; then the app
gets exactly that.

## Storage

Schema v54. `routing_profiles` holds the profiles (`data`: the JSON as it came, `v2raytun`: the
admin's own export). `bundle_templates` and `key_bundles` have `routing_none` (no rules) and
`routing_stopped_at` (since when, unix seconds), a template also has `routing_profile_id`. The switch, the
default profile and v2rayTun's switch are the `schema_meta` value `routing`. The subscription endpoint
reads them in the same pass as the bundle.

Audit: `routing_switched`, `routing_v2raytun_switched`, `routing_profile_created`,
`routing_profile_updated`, `routing_profile_deleted`, `routing_default_changed`,
`routing_v2raytun_export`, `routing_template_choice`, `routing_person_switched`.

## Check by hand

1. «🧭 Маршрутизация» shows «Выключено» and the profile «RU без VPN». Update a subscription in the app:
   nothing changed.
2. The profile → «📤 Экспорт», open the link on your own phone in Happ. A Russian site opens and shows
   your real IP, a foreign one shows the VPN's.
3. «▶️ Включить», update the subscription in Happ and INCY: the profile is there and switched on.
4. On the card of your subscription switch it off, update again: the routing of the app is off.

## Rollback

«⏹ Выключить» first, and leave it for one update period: an older release does not send the command,
and the apps would keep the rules. Then the version can be rolled back; one to a release with a schema
below 54 restores the database of that release's deploy backup
([version-rollback.md](version-rollback.md)).
