# Geo files: geoip.dat and geosite.dat from this server

Русская версия: [geo-files.ru.md](geo-files.ru.md).

**🛡 Админ-панель → 🧩 Протоколы и маршрутизация → 🔗 All-in-One → 🧭 Маршрутизация → 📦 Geo-файлы**,
superadmins only.

An app looks a rule like `geosite:category-ru` up in the files `geosite.dat` and `geoip.dat`. The whole files
weigh about 28 MB, and on a weak network a phone does not manage to download them. The bot can give out small
ones at its own address, with the categories the rules use and nothing else: about 430 KB for the starter
profile.

**After the deploy this is off**: the profiles name GitHub's files, as before.

This is not the geodata of Xray itself on the server: that one lies elsewhere and is not touched here.

## How it works

1. The bot downloads the whole latest release of `Loyalsoldier/v2ray-rules-dat`, compares the sha256 with the
   published one and checks that the files can be read.
2. From these originals it builds two small files: the categories of all the profiles and the admin's own
   ones. `private` is always in both.
3. The subscription server gives them out, on the same port and with the same certificate.
4. In the profile a subscription gets, `Geoipurl` and `Geositeurl` become the bot's addresses. The saved
   profile does not change; an export gets the bot's addresses too.

When the rules change, the files are built anew at once. A category that left the rules stays in the files for
30 days: an app with the old rules and new files without it would not start.

When there are no files, or they lack a category the profile names, the profile keeps the links to GitHub. When
anything fails (the download, the check, the build), the former files are given out: new ones take their place
in one atomic step.

A category the downloaded originals do not have is an error when the profile is saved, not on a person's phone.
While there are no originals on the disk, this cannot be checked and the profile is saved.

## The screen

* **▶️ Включить / ⏹ Выключить**: a plan, then the TOTP code. Switching on downloads and builds the files first
  and changes the addresses only after that. Switched off, the files stay in place for the apps that have not
  updated their subscription yet.
* **🔄 Обновить сейчас**: runs in the background, the steps are in the same message. A restart of the bot does
  not matter: it begins the update again. No code.
* **↩️ Вернуть прошлую версию**: a plan, then the code. The files are built from the previous original. The
  schedule does not take the version you went back from again, it waits for the next one; «Обновить сейчас»
  does take it.
* **🗓 Когда обновлять**: off, once a day or once a week (the default), the hour and the day in the zone of the
  settings ([timezone.md](timezone.md)). The stored time is UTC. After a failure there are two more tries an
  hour apart, then a message to the superadmins and a pause of 20 hours. «🗓 Расписание» has a line about it.
* **✍️ Свои категории**: see below.
* **🔍 Проверить раздачу**: the bot downloads both files at the public address, straight and through every
  relay, and checks the certificate, the sha256 and the size. It does so from the server itself, so it does not
  show a block at a person's provider.
* **🔎 Проверить домен или IP**: which categories have it, and where it goes by the default profile.
* **Скачано за сутки**: how many times each file was sent whole. Only numbers by the hour are kept, no
  addresses and no subscriptions. The bot's own check is not counted.

## Your own categories

Sites and addresses the common files do not have. A name starts with `my-`, so it never meets a category of the
original. Up to 10 categories with up to 1000 entries each, as a message or a file, one per line:

```
example.com            # with its subdomains
full:www.example.com
keyword:word
192.0.2.0/24
```

In a profile's rules such a category is `geosite:my-direct` (the sites) and `geoip:my-direct` (the addresses).

* The originals do not change, and an update does not touch your categories: they are in the bot's database.
* GitHub does not have them. So a profile that names one can be saved only while the bot gives the files out,
  and that cannot be switched off while a profile names one.
* A category the rules name cannot be deleted.
* v2rayTun does not get them: it has its own geo files.
* The [configs of Xray](subscription.md#configs-of-xray-auto) have the entries of such a category in the place of its
  name: an app starts a config before it has downloaded the files. That is up to 300 entries for all the categories
  together; one that no longer fits is left out, with a `WARNING` in the journal of `vpn-bot-subscription`.

## The address

`https://<name>:<subscription port>/geo/<secret>/geoip.dat` and `…/geosite.dat`.

* The name is the one the app asked for the subscription by, when it is one of the bot's (the main one or a
  relay's) and the certificate covers it. Otherwise the main one.
* The secret is random and stays the same. It is not a subscription token and does not tell whose it is.
* `geoip.dat.sha256` and `geosite.dat.sha256` lie next to them.
* A wrong secret, name or method gets the same empty `404` as any other address.
* The answer has an `ETag`: a file that did not change is answered `304` without a body.
* It has a limit of its own: 60 requests in 10 minutes from one address, 1200 for everybody who comes through
  one relay. It does not affect the limit of the subscriptions.

## Storage

| Where | What |
|---|---|
| `/var/lib/vpn-bot-geo/originals/<release>/` | the originals, the last two (0644, root) |
| `/var/lib/vpn-bot-geo/served/` | the files given out, the sha256 is in the name |
| `/var/lib/vpn-bot-geo/serving.json` | what is given out now, the secret, the sha256, the categories |
| `schema_meta`, key `geo` | the switch, the schedule, the version |
| `schema_meta`, key `geo_own` | your own categories |
| `/run/vpn-bot-subscription/geo.json` | the downloads by the hour |

The bot makes the folder itself, the subscription server only reads it. It is not in the backup: after a restore
on another server the bot downloads the files itself, and the addresses change with the next update of the
subscriptions.

The files are read as a stream, outside the event loop. A build takes a fraction of a second and less than
20 MB of memory. The files take about 60 MB on the disk, and 200 MB have to be free before a download. The
server needs access to `github.com`.

Audit: `geo_switched`, `geo_updated`, `geo_rolled_back`, `geo_schedule`, `geo_own_saved`, `geo_own_deleted`.

## Checking by hand

1. Open the screen: «Выключено». Update the subscription in the app: the geo files come from GitHub as before.
2. «▶️ Включить», confirm. The screen shows the version, the sizes and the categories.
3. «🔍 Проверить раздачу»: ✅ straight and through every relay. When a relay shows «порт подписки здесь не
   открыт», the subscription's address through it is not given out either.
4. «🔎 Проверить домен или IP»: a Russian site goes direct, a foreign one through the VPN.
5. Update the subscription in Happ and INCY. The geo files' addresses in the app's rules are the bot's now,
   «Скачано за сутки» has grown, the sites open as before.

## Going back

First «⏹ Выключить», and wait for one update period of the subscriptions: the apps return to the links to
GitHub. The former version does not give these files out, so an app that did not update its subscription in time
cannot download them again; the ones it has keep working. The folder `/var/lib/vpn-bot-geo` can be deleted. The
database schema does not change.
