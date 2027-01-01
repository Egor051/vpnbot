# Own key types

An own type is a factory key type (its **base**) with settings of the client's side: another fingerprint, an XHTTP
mode, a number of connections. The settings live on the client's side only: in the link and in the
[other formats of a subscription](subscription.md#the-formats). Nothing changes on the server: not the inbound, not the
client's UUID, not its label.

Russian version: [key-types.ru.md](key-types.ru.md).

**While there are no own types, nothing changes**: subscriptions and keys are served byte for byte as before.
`tests/test_issued_unchanged.py` checks it: a database made by the code of v3.9.0 is upgraded and serves the same links.

## What a type is

| Field | What it is |
|---|---|
| code | the name in Latin letters, `^[a-z0-9][a-z0-9-]{0,19}$`, but not `new`. It never changes and is not given out again after a delete: a key remembers its type by it |
| name | up to 32 characters, not a factory one and not another type's |
| base | one of the five: VLESS TCP, VLESS XHTTP · Basic / Multi-connection / Anti-blocking, Hysteria2. It never changes |
| settings | below; an empty one means «as usual» |
| name in the client | a [name template](key-templates.md#names) or nothing |
| access | who may issue himself a single key: the admins only (the default) or everybody |

There can be up to 20. A template, its text and the mini app write a type as `own:<code>`:

```
own:vless-safari | all servers | {flag} {type}
```

## The base and the slot

The place of a key in a subscription is its **slot** on a server. The slot of a factory key is its type, the slot of a
key of an own type is `own:<code>`. So VLESS TCP and two own types on it are three keys of one server, and the same type
is never on one server twice.

Everything else is the base's: the protocol and the policy of the server ([servers.md](servers.md)), the coloured circle,
`{proto}`, `{profile}`, the internal label. When VLESS is switched off on a server, the types on it are not served
either.

## The settings

| Base | Settings |
|---|---|
| VLESS TCP | `fingerprint`, `spiderX` |
| VLESS XHTTP | the same, `mode`, `xPaddingBytes`, `noGRPCHeader`, `scMaxEachPostBytes`, `scMinPostsIntervalMs`, `xmux.*` |
| Hysteria2 | none in the link, only the name and the name in the client |

| Setting | Value | «As usual» |
|---|---|---|
| `fingerprint` | firefox, chrome, safari ([why these](configuration.md#xray-vless-reality)) | what the user chose. The type's goes first |
| `spiderX` | a path from `/`, up to 128 characters | the key's path, with the pool and the rotation. The type's does not rotate |
| `mode` | `auto`, `stream-one`, `stream-up`, `packet-up` | `XRAY_XHTTP_MODE` |
| `xPaddingBytes` | a number or `a-b` inside the server's range (100–1000) | the client decides |
| `noGRPCHeader` | yes | the client decides |
| `scMaxEachPostBytes` | from 10,000 to the server's limit (1,000,000) | the client decides |
| `scMinPostsIntervalMs` | 1–1000 | the client decides |
| `xmux.maxConnections` | 1–16 | the client decides |
| `xmux.maxConcurrency` | 1–128, not together with `maxConnections`: Xray would not start | the client decides |
| `xmux.cMaxReuseTimes` | 1–10,000 | the client decides |
| `xmux.hMaxRequestTimes` | 1–100,000 | the client decides |
| `xmux.hMaxReusableSecs` | 10–86,400 | the client decides |
| `xmux.hKeepAlivePeriod` | 0–3600, one number only: Xray reads no range here | the client decides |

**In a config of Mihomo and sing-box** ([the formats of a subscription](subscription.md#the-formats)) the same settings
hold, but there is no `spiderX`, and only Mihomo has the XHTTP keys. Which field stands for which setting is written in
`services/client_nodes.py`; `tests/test_client_nodes.py` stops a setting for which that has not been decided.

A type on «Multi-connection» or «Anti-blocking» starts with a copy of the profile's settings and lives on by itself:
a change of the profile in a later version of the bot does not touch it.

**The limits of the server** are read from the live Xray config, from the inbound `XRAY_XHTTP_INBOUND_TAG`. When it
cannot be read, Xray's defaults count: `auto`, 1,000,000 and 100–1000. The modes:

| On the server | The client may use |
|---|---|
| `auto` | any |
| `packet-up` | `packet-up` |
| `stream-up` | `stream-up`, `stream-one`, `auto` |
| `stream-one` | `stream-one`, `auto` |

`auto` of a client is `stream-one` through REALITY, so a server in `packet-up` would refuse it.

**Warnings**, which never keep from saving:

* `scMaxEachPostBytes` and `scMinPostsIntervalMs` work in `packet-up` only;
* with any field of `xmux` set the client puts in none of its own values (6 connections, 600–900 requests, 1800–3000
  seconds), and a field that is not set means «no limit».

## The section «🔧 Свои типы ключей» (Own key types)

Admin panel → «🔗 All-in-One» → «🧩 Шаблоны подписок и ключей» → «🔧 Свои типы ключей», SUPERADMIN only.

* **The list**: the name, the base, the access, how many active keys.
* **«➕ Новый тип»**: choose a base and send a name. Or «🧩 В редакторе», «📥 Из ссылки или JSON», «📝 Из текста». Only the
  admins can use a new type.
* **The card**: every setting with its technical name in brackets; an empty one is shown as usual, with what that means.
  Below it, «🔒 Задаёт сервер» (set by the server): the address, the port, the SNI, the REALITY key, the shortId, the
  flow, the path. They are shown and cannot be changed: they must match the server or the key does not connect.
* **A setting**: a short explanation, buttons where there is a finite choice, else a typed value. «↩️ Обычное» puts it
  back.
* «✏️ Название» (the name), «🏷 Имя в клиенте» (the name in the client), «👁» (who may issue himself a key),
  «📋 Копировать» (a copy), «🗑 Удалить» (the delete).

While nobody has a key of the type, a change is saved at once. When somebody has, the bot shows «was → now» first, and
how many subscriptions get the change at their next update and how many single keys have to be copied anew. «✅ Сохранить»
saves it. The access touches nothing that is issued and is saved at once. No TOTP: the server and the rights stay as they
are.

A button of an old message does not write over somebody else's change: it carries the state of the type it was shown
with, and is refused when that is another one.

### As text

«📝 Редактировать текстом» sends the type as a message and a `.txt` file, and takes either back:

```
type: VLESS Safari
version: 3f9a1c0e
base: vless-tcp
access: admins
name in the client: {flag} {type}

fingerprint: safari
spiderX:
```

An empty setting is as usual. A line that is not there leaves its field (in a new type: what the profile of the base
has). The words are read in Russian and in English, lines with `#` are skipped. All the errors come in one answer with
their lines. If the type has been changed since, the bot shows the difference with what there is now. The format is
`services/key_type_document.py`.

«🧩 Редактор» is the same text as a form in a page inside Telegram, with explanations and errors in place; the button is
there while the page can be opened: [miniapp.md](miniapp.md#the-form-of-a-key-type).

### From a link or JSON

«📥 Из ссылки или JSON» takes the client's settings of a ready key: a `vless://…` link or JSON of an Xray config —
`extra`, `xhttpSettings`, `streamSettings` or a whole outbound. Up to 16 KB, a message or a file. The base is found
by itself: «Basic» for XHTTP, VLESS TCP for TCP.

The bot shows what was taken, what did not fit (with the reason), what was skipped (the address, the UUID, the SNI, the
keys, the path and the `flow` are our server's to say) and what is not supported (`downloadSettings`, `headers`, the
parameters of sessionID, seq, uplink and the obfuscation of the padding: the server would need the same). Only a button
saves it. On the card of a type that exists only what the source has a say about changes.

**A link is somebody's access.** The message is deleted before it is read. When Telegram does not let the bot delete it,
the bot asks to do it by hand. The address, the UUID, the keys and the path get into no database, log, audit log or
answer: of a field that is not taken only its name is left.

### The test key

«🧪 Выдать себе тестовый ключ»: choose a server and get an ordinary single key of the type for 24 hours, with the note
`Test: <name>`, the link and the QR code. The limits and the policies of the servers are those of every other key.
«🚫 Отозвать тестовый ключ» ends it at once. Check that the key connects, sites open, a video plays without a break.

## Single keys

Own types stand in «Создать ключ» behind the factory ones, in both wizards — the user's and the admin's —, when the type is
for this person, the protocol of its base is on and some server issues such a key. The access is checked once more when the
key is issued: a button of an old message is no way around it. «🔑 Одиночные ключи» shows own types too; they lead to their
cards.

When the type sets a fingerprint, the wizard does not ask for one, and the card of a key says «Fingerprint is set by the
type: safari» in place of the button. When the fingerprint of a subscription is changed, the bot says how many keys took it
and how many kept their own; with nothing to change there is no button.

## When a change reaches people

The settings come in when a link is built; a key stores only the code of its type. So:

* a changed setting or name reaches the **subscriptions** at their next update, with no key issued anew;
* a **single key** is in the app as a link already: it has to be copied again;
* a user changes the fingerprint of a subscription — the keys of the types with a fingerprint of their own keep it, the
  user's choice is stored for the rest.

The name of a key: the name template of its line in the subscription → the type's → the style's. A single key of an own
type is named by the type, else as usual; the name template of the base's single keys does not apply to it. `{type}` is
the name of the type, empty for factory keys. If there was a placeholder `type` of your own already, its value counts.

## Deleting, and what can go wrong

* A type cannot be deleted while a template or a live key names it: the bot lists where it is, with a button to each. The
  check and the delete are one operation, and the creation of a key checks the type once more when it is written, so no
  key is left without its type. The revoked keys of a deleted type open as keys of its base.
* If a type is not there all the same, or its settings are damaged, the key is served with the settings of the base and
  the log gets a WARNING. The subscription does not break.
* A template is not saved with a type that is not there.

## Storage and rollback

Schema v56: the table `key_types` (a deleted type keeps its row, with `deleted_at`) and `vpn_keys.own_type`, the code
without a foreign key, like `relay`: deleted keys are kept for good. The subscription process reads the types in the same
pass as the subscription, and only when it has a key of an own type.

The creation, a change (the old and the new value) and the delete are written to the audit log: `key_type_created`,
`key_type_updated`, `key_type_deleted`.

A rollback to a release with a schema below 56 restores the database from that release's deploy backup
([version-rollback.md](version-rollback.md)).
