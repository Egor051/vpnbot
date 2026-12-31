# Device limit

How many devices a person may have on their subscriptions. The bot counts them from the first update of a subscription on
and limits nobody until an admin sets a limit. Then a new device beyond it gets the reason in place of the servers.

🇷🇺 Русская версия: [devices.ru.md](devices.ru.md)

## What takes a place

| | Places |
|---|---|
| a device that a subscription of the person is on | one, in however many of their subscriptions |
| an active single key (VLESS, Hysteria2, AmneziaWG) | one: which device it is on is not known |
| a key of a subscription, SOCKS5, MTProto | none |

- A device is the HWID its app sends with each update of the subscription. Each app makes one of its own: **Happ and INCY
  on one phone are two devices**, and an app that is installed anew may be a new one.
- Whoever has a place keeps it. That goes for the devices that were there before the limit, and for all of them when the
  limit becomes lower than their number.
- A place is free again when the device is unbound, when its subscription is revoked or deleted, and when the app has not
  updated the subscription for 60 days.
- The HWID is what the app says. The limit stops a link that goes from hand to hand, not somebody who forges an HWID.

## The limit

- **The common one** is «⚙️ Параметры → 🔗 Подписка → Лимит устройств» (`DEVICE_LIMIT_DEFAULT`); `0`, the factory value, is
  no limit.
- **A person's own one** is on their card: «📱 Устройства → ✏️ Изменить лимит». It replaces the common one, and so
  does «Без лимита».

**With a limit only the apps that send an HWID get the subscription:** Happ, INCY, v2RayTun and some others. Before you set
the common one, look at its card: it says how many subscriptions were updated in the last 30 days, how many of them by an
app that sends none, and which app that is. These people are left without a subscription. The count begins with the
update that brings this limit, so give it a day or two.

| Who asks | What they get while there is a limit |
|---|---|
| a device that has a place | the servers |
| a new one, a place is free | the servers and the place |
| a new one, no place is free | «Лимит устройств: 3 из 3, отвяжите старое в боте» |
| the same, and only single keys take the places | «Лимит устройств: 1 из 1, удалите одиночный ключ в боте» |
| an app that sends no HWID | «Это приложение не сообщает устройство, возьмите Happ, INCY или v2RayTun» |
| Happ, INCY or v2RayTun without an HWID | «Приложение не сообщило устройство, включите отправку HWID в его настройках» |

The answer has the form of [a stopped subscription](subscription.md#a-stopped-subscription): one entry whose name is the
reason, in the language of the owner. When the subscription is stopped as well, that reason comes first.

A single key for a person without a free place is refused, whoever issues it. A subscription is issued as always: its
devices take their places when they come.

The limit is about the subscription, not about the connection. A device that was unbound or refused keeps the servers it
already has until it updates the subscription, and a link copied out of the app works on. To take the access away for
good, revoke the subscription.

## The screens

«📱 Устройства: 2 из 3» is on the card of a person, for a superadmin. The person has it in «👤 Личный кабинет» and on the
card of their subscription, but only while there is a limit for them.

- **The list** shows the model, the system, the app and when it last updated the subscription, how many places the single
  keys take, and which apps of the person send no HWID.
- **«❌»** unbinds a device after one question. A person unbinds one in 24 hours, a superadmin any number. Delete the
  subscription in the app on the old device first: otherwise it takes the free place again at its next update.
- **«✏️ Изменить лимит»** is the superadmin's: 1 to 20, «Без лимита» or the common one.

The code of the second factor is not asked for: it is about one person and the next press undoes it. The audit has
`user_device_limit_set` and `user_device_unbound`.

## What is stored

`data/subscription.db`, a file of its own next to `vpn.db`. The subscription endpoint writes it, so the limit works while
the bot is down; `vpn.db` stays read-only for the endpoint.

- For a device: the person, the SHA-256 of the HWID, the subscription, the system, the model, the app, the first and the
  last time. For an app: the subscription and the last time. **No IP address and no HWID itself.**
- What has not come for 60 days is deleted.
- **It is in no backup.** After a move to a new server the devices are written down again as they come. With a limit the
  places then go to those who come first, also when more devices had one before.
- When the file cannot be used, the subscriptions are served and the journal of `vpn-bot-subscription` has an `ERROR`: a
  failed count disconnects nobody. A damaged file becomes `subscription.db.broken`, and a new one is begun. An app that
  sends no HWID is refused all the same, no file is needed for that.

An HWID is 10 to 64 letters, digits, `-` and `=` in the `x-hwid` header; anything else counts as none. `x-device-os`,
`x-ver-os` and `x-device-model` are cut to 64 characters. A refusal carries `x-hwid-active: true`. The headers
`x-hwid-max-devices-reached`, `x-hwid-limit` and `x-hwid-not-supported` are not sent: an app may drop the whole answer
because of them, and the reason with it.
