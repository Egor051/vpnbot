# Subscription and key templates

What an all-in-one subscription holds, what the client calls its keys and what a user reads when
choosing is a template the superadmin edits in the bot. Two are there from the start, «Базовая» and
«Расширенная»; they can be changed, put back to their factory look and deleted like any other.

Russian version: [key-templates.ru.md](key-templates.ru.md).

**Nothing changes until the admin changes it.** Subscriptions of an untouched «Базовая» or
«Расширенная» are served byte for byte as before templates, and every single key keeps its name.

## Where it is

Admin panel → «🔗 All-in-One» → «🧩 Шаблоны подписок и ключей» (SUPERADMIN, with
`SUBSCRIPTION_ENABLED=true`):

| Screen | What it does |
|---|---|
| the list | every template (⭐ the default, the number of active subscriptions), «➕ Новый шаблон» (empty, a factory composition or from text), «🔤 Плейсхолдеры», «🔑 Одиночные ключи», [«🔧 Свои типы ключей»](key-types.md) |
| a template | its style, its order, who sees it, the keys as listed, **the names a sample of each key gets now** (with the servers that are handed out now); rename, description, members, [order](#the-order-of-the-keys), style, who sees it, [«⚡️ Авто»](#auto), «⭐ по умолчанию», copy, «🔁 Применить к существующим (N)», «↪️ Перенести подписки (N)», «↩️ Вернуть заводской вид» (a changed «Базовая» / «Расширенная»), delete |
| «📝 Описание» | the text on the «Выберите вид подписки» screen, one per language, previewed before it is saved |
| «📝 Редактировать текстом» | the whole template as one text, a message or a file, [below](#a-template-as-text) |
| «🧩 Редактор» | the same text in a page inside Telegram, once that page can be opened: [miniapp.md](miniapp.md) |
| «🧱 Состав» | «➕ Добавить ключ» (the key, then its servers); for each key — «🔑 Сменить ключ» (another key), «🖥 Сменить серверы» (other servers), up / down, a name template or back to the style's name, remove |

## A template

A template is a name, a description, a **style** (basic / extended), an **order** and a list of **keys** (the
code calls a line of it a member). A line is:

* a key: VLESS TCP, VLESS XHTTP · Basic, VLESS XHTTP · Multi-connection, VLESS XHTTP · Anti-blocking,
  Hysteria2 — or [a type of your own](key-types.md) on one of them;
* the [servers](#the-servers-of-a-key) it is issued on;
* a **name template**, or none: then the key is named by the style's rule.

A server gives a subscription keys only while its page in «🖥 Серверы» says so ([servers.md](servers.md)): in
subscriptions, not hidden in this template, the protocol not switched off — main and the chosen relays
included, a relay being enabled too. «➕ Добавить ключи в подписки» there adds the keys each subscription's own
template issues on that server, and nothing to a subscription whose template has none.

The **style** is what a subscription made from the template is: a basic one shows no colour legend; a key
without a name template is named by that kind's rule.

### The servers of a key

| Choice | Where the key is issued |
|---|---|
| **Все серверы** (all servers) | main and every relay handed out in subscriptions. A new relay gets here by itself. The factory compositions are made of it |
| **Только main** (main only) | main |
| **Все relay** (all relays) | every relay handed out in subscriptions, without main |
| **Relay в РФ** / **Relay за рубежом** (in Russia / abroad) | only the relays that stand there ([failover.md](failover.md)). A relay without a place belongs to neither |
| **Выбрать…** (choose) | the ticked servers: main and any relays. A relay that is off or not handed out can be ticked, but gives no key for now |

A new relay and a changed place reach issued subscriptions through «🔁 Применить к существующим». The same key
on the same server is issued once: when two lines give it, the name is the earlier one's.

### The order of the keys

«↕️ Порядок» says how the keys on several servers stand in the app. For two keys on all the servers and the
relays `ru1` and `he2`:

| By server (the default) | By protocol |
|---|---|
| VLESS main, Hysteria2 main | VLESS main, VLESS ru1, VLESS he2 |
| VLESS ru1, Hysteria2 ru1 | Hysteria2 main, Hysteria2 ru1, Hysteria2 he2 |
| VLESS he2, Hysteria2 he2 | |

* **By server**: the keys with the same choice of servers go in groups, first all of them on main, then all on
  the first relay and so on. The group stands at the place of the first of them.
* **By protocol**: each line of the list gives its keys on all of its servers at once.
* The servers always go like this: main, then the relays in the order they were added.
* A key on one server stands where the list puts it, whatever the order. When a template has only such keys,
  its card says so.

The order changes the place of the keys and `{n}` in the names, not the keys: «🔁 Применить к существующим»
creates and revokes nothing after it. Issued subscriptions show it at their next update, so the bot asks
before the save.

### Changing the list

«🔑 Сменить ключ» and «🖥 Сменить серверы» change a line in its place: its position and its name template stay,
the name is checked again on all of its new servers. A button of an old message changes nothing when the list
has changed since: the bot says so and asks to open «🧱 Состав» again.

### A new template

«➕ Новый шаблон» asks what to start from: **empty**, **Базовая (заводская)** or **Расширенная
(заводская)**. The factory compositions live in the code (`services/key_templates.FACTORY_MEMBERS`)
and are there even when «Базовая» and «Расширенная» themselves are changed or deleted. Only admins see
a new template at first: open it with «👁 Кому доступен» when it is ready. An empty template is offered
to nobody, cannot be the default and takes no subscriptions.

«📋 Копировать» on a card is something else: a copy of that very template, its descriptions, order and
«⚡️ Авто» included. A new template is ordered by server and has «⚡️ Авто» off.

### The factory look

«↩️ Вернуть заводской вид» is on a changed «Базовая» or «Расширенная». The keys, their names, the
order (by server), the style and the name become the factory ones (the name stays when another template took it);
the description, who sees it, «⚡️ Авто» and the default mark stay. Issued subscriptions show the old names and
order at their next update; their keys change only through «🔁 Применить к существующим».

The routing rules its subscriptions carry — the default profile, another one or none — are chosen on the
card with «🧭 Маршрутизация» ([routing.md](routing.md#who-gets-which-profile)). The text of a template does not hold them.

### “Auto”

«⚡️ Авто» ("Auto" in English) on a template's card opens a screen with a switch. After the deploy every template has it off,
and nothing changes. While it is on, Happ and INCY get ready configs instead of the links. «⚡️ Авто» stands first in them: the
app itself takes the fastest server and leaves one that stops answering. What the configs hold and how much traffic the
checks of the servers take: [subscription.md](subscription.md#configs-of-xray-auto).

* The keys, their names and the link of a subscription stay what they are. Issued subscriptions get the new form at their
  next update, and the same button gives the old one back.
* The screen shows how many keys «Авто» would have with the servers of now. With fewer than two the apps get the usual
  links.
* The text of a template does not hold the switch. A copy of a template and a subscription's own template keep it.

## The description on the choice screen

Under each template's name the «Выберите вид подписки» screen shows its description. The admin's own is
shown for any template, Russian and English apart; without one in the user's language the automatic text
in that language is shown (the template's protocols).

* «📝 Описание» → the language → the bot sends the current text to be copied and changed.
* Up to 500 characters; line breaks and emoji stay. Formatting is bold, italic and a link, with
  Telegram's own tools or as `**bold**`, `__italic__`, `[text](https://example.com)`; `\` in front of a
  mark keeps it a character. HTML is just text.
* `{protocols}` — this template's protocols switched on now. Any other placeholder is an error before
  the save.
* Before the save the bot shows the whole screen as a user will see it. It must fit one Telegram message
  (4096 characters): a description that makes it too long is not saved.
* «↩️ Вернуть автоматическое» drops the admin's text. A description does not affect issued
  subscriptions and keys.

What the screen says about relays it counts itself, from the real composition of the templates shown:
the same for all — one note at the bottom; different — a line under each, under the admin's own
description too; a template without a relay — nothing. A relay hidden in a template is not named for it. «Каждый ключ» is said only when every key really has a copy through each relay
named, otherwise «Есть ключи через relay: …».

## A template as text

«📝 Редактировать текстом» on a card sends the template as a message that is copied whole and as a `.txt`
file with the same content. Change it and send it back either way. When the text does not fit one message,
only the file is sent and a file is expected. «➕ Новый шаблон» → «📝 Из текста» sends a sample.

```
template: Family
version: 3f9a1c0e
style: basic
order: by server
access: everyone
description ru: Для домашних устройств
description: For the devices at home
  and for the summer house

vless-tcp         | all servers        | {flag} Main {rand}
hysteria2         | direct + relay:ru1 | {flag} Fast
vless-xhttp-base  | relays in Russia   |
```

* The order of the lines is the order of the keys in the client. How the keys on several servers stand is
  `order`: `by server` or `by protocol` ([above](#the-order-of-the-keys)). A line you delete removes the key.
* Keys: `vless-tcp`, `vless-xhttp-base`, `vless-xhttp-multi`, `vless-xhttp-antisib`, `hysteria2`,
  [a type of your own](key-types.md) — `own:<code>`. The words of
  before (`vless`, `xhttp-base`, `hy2` and the others) are read as they were.
* Servers: `all servers`, `direct` (main), `all relays`, `relays in Russia`, `relays abroad`, `relay:<name>`, or
  several with a plus: `direct + relay:ru1`.
* The factory composition as it was written before (`direct` and `all relays` on lines of their own) is read as
  today's: «Базовая» stays a factory one.
* The third column is the name template, empty for the style's name. It is everything after the second `|`,
  so a `|` in the name itself needs no escape.
* Style: `basic`, `extended`. Access: `everyone`, `admins`.
* A description may take several lines: every further one starts with two spaces, and whatever is in it
  (`#`, `|`, `style: …`) is text. An empty description is the automatic one. The rules are the same as
  [above](#the-description-on-the-choice-screen).
* A line that starts with `#` is a comment.
* The Russian words are read too (`шаблон`, `стиль: базовая`, `доступ: всем`, `напрямую`, `все relay`,
  `relay в РФ`, `relay за рубежом`, `все серверы`, `порядок: по серверам`, `по протоколам`). There `описание` is the Russian description and `описание англ` the
  English one.
* A field that is not there (but for `template`) changes nothing. Without the `template` line the text is
  refused: it is half of a message Telegram split.

The bot checks the whole text at once and lists every error with its line. Without errors it shows what
changes, the names in the client, the choice screen when a description is new, and one «✅ Сохранить». After
the save of a template with subscriptions it offers «🔁 Применить к существующим» right away.

`version` is a digest of the content. When the template was changed while you were editing the text, the bot
says so and shows the difference with what is saved now. It replaces nothing silently, and does the same
when the template changes while the difference is on the screen.

A file is up to 128 KB, in UTF-8, UTF-16 or Windows-1251.

The placeholders and the single keys are edited the same way, by the button on their screens:

```
version: 1b2c3d4e

city = Helsinki
city@ru1 = Moscow
```

```
version: 5f6a7b8c

vless-tcp   | everyone | {flag} {label}
hysteria2   | admins   |
```

A placeholder's line you delete deletes the placeholder; one in use cannot be deleted. In the single keys a
line that is not there changes nothing.

## A subscription's own template

The superadmin has «🧩 Сделать личный шаблон из этой подписки» on a subscription's card (somebody else's
is opened from «👥 Пользователи» → the user → their keys). The bot makes a template of the keys it has, with
the same names in the same order, and moves only this subscription to it. The keys and the link do not
change. Then change the composition and press «🔁 Применить к существующим». Only admins see the template.

## Names

A name template is text with placeholders. It changes **only the display name** — the `#fragment` of
the link. The internal labels (`xray_tcp_*`, `xray_http_*`, `hy2_*`, the Xray client email) never
change: `reconcile_email_labels`, the traffic statistics and the anomaly detector rely on them.

| Placeholder | Value |
|---|---|
| `{rand}` / `{rand:N}` | the key's random tag (5 / N characters, N ≤ 12) — drawn **once when the key is created and stored** (`vpn_keys.name_rand`), so the names in the client stay the same at every subscription update |
| `{proto}` | VLESS / XHTTP / HY2 |
| `{profile}` | the XHTTP profile (base / multi / antisib), empty otherwise |
| `{route}` | `main` or the relay's name |
| `{relay}` | the relay's marker (its label), empty on main |
| `{flag}` | the exit country's flag (`SERVER_FLAG_EMOJI`) |
| `{mark}` | the key's colour circle (🟢🟡🟠🔴) |
| `{n}` | the key's number in the subscription (not in a single key) |
| `{label}` | the key's internal label |
| `{type}` | the name of the key's [own type](key-types.md), empty for a factory one |
| your own | «🔤 Плейсхолдеры»: a name and a value (text or emoji), optionally a value of its own per server (`main` or a relay's name) |

Everything is checked **when the template is saved**, never when a key is issued: more than 40
members, an unknown placeholder, `{n}` in a single key, `{rand:N}` out of range, unbalanced braces, control characters,
and the name a sample key gets on every server the key can be on — at most 64 characters and at
most 256 bytes percent-encoded. A placeholder's new value is checked against every template that uses
it; a placeholder in use cannot be deleted. Should a name still not fit at render (a relay's label
grew), that key is served under the style's name — a subscription is never refused for a name.

## Single keys

«🔑 Одиночные ключи»: for each single key type — who may issue it to themselves in «Создать ключ»
(every approved user / admins only; the staff always see every type) and its name template (none:
today's name). «Создать ключ» offers only what the user may issue; a replayed button of a type that
is not offered is refused. AmneziaWG is not in the list: its config file carries no link name.

## Who sees a template

Every approved user, or admins only. «Создать ключ» → «All-in-One» offers the templates the user may
pick that would hold a key now (the default first; a key on a relay counts only while that
relay is enabled and handed out in subscriptions). A replayed button of a template the user may not pick is refused.
The subscription's card shows the name of its template.

## A change of a template in use

Issued subscriptions are **never changed automatically**:

* a change of the **members** reaches them only through «🔁 Применить к существующим (N)»: a dry-run
  plan first (per subscription: the keys to create `+`, to revoke `−`), then «✅ Выполнить» — TOTP
  `key_templates_apply`, run in the background with the All-in-One progress message and report (one
  bulk run at a time, shared with «🔗 All-in-One» and the relay card). Each subscription changes
  atomically through `KeyBundleService` — a key that cannot be created rolls back what was created
  for that subscription, which stays as it was, and the others go on; the report lists the failures,
  a re-run finishes them. A bot that restarts in the middle goes on by itself, in the same message;
* a change of the **names or the order** of the keys they already have reaches them at their next
  subscription update — the save asks first («Изменятся имена… Сохранить?»). Removing a key from the list counts:
  until «Применить» its key is still served, last and under the kind's name;
* «↪️ Перенести подписки» moves them to another template (the same plan and per-subscription apply);
* the **delete** of a template with active subscriptions is «Перенести подписки в … и удалить»: a plan,
  TOTP, the move, and the template is deleted once nothing uses it. When a subscription could not move,
  the template stays and a repeat finishes. The default template first gives the mark to another one.
  The last template cannot be deleted. A revoked subscription does not pin a template.

Every change is in the audit log (`key_template_*`, `key_placeholder_*`, `key_single_type_saved`).

## Storage

Schema v49: the table `bundle_templates` («Базовая» and «Расширенная» are seeded), `key_bundles.template_id`
(ON DELETE RESTRICT; every existing subscription gets the template of its kind) and
`vpn_keys.name_rand` (every existing key gets one). The placeholders and the single key types are two
`schema_meta` values. The subscription endpoint reads the template and the placeholders in the same
pass as the bundle; the deploy restarts `vpn-bot-subscription` with the bot.

Schema v51: `bundle_templates.description_en` (the English description; `description` is the Russian
one) and `builtin = 0` everywhere: no template is locked any more. The descriptions of an admin's own
templates were shown to everybody, so the migration writes them to both languages. The description of
«Базовая» and «Расширенная» was seen by the admin only — now the users with Russian see it too.

Schema v55: `bundle_templates.key_order` (`server` for every template there is) and the short factory
compositions. The migration rewrites a composition that is exactly the former factory one, without names of
its own: the 4 lines of «Базовая» become two on all the servers, the 10 of «Расширенная» five. The keys and
their order stay the same, for an admin's own templates with that composition too and also while a relay is
off, hidden or out of subscriptions (`tests/test_template_servers.py`). Other templates are not touched.

Schema v59: `bundle_templates.auto`, `0` for every template there is.

## Rollback

Changes are undone in the bot: «↩️ Вернуть заводской вид» and «🔁 Применить к существующим», an own
template by its delete with a move. Nothing of this needs a version rollback; one to a release with a
schema below 59 restores the database of that release's deploy backup ([version-rollback.md](version-rollback.md)) — with
everything written after it.

## After the deploy

* «🧩 Шаблоны» lists the same templates with the same numbers of subscriptions, without 🔒;
* «Базовая» shows 2 lines «Все серверы», «Расширенная» 5, every template «⚡️ Авто: выкл»;
* an existing subscription's link serves the same profiles under the same names in the same order as
  before;
* «Создать ключ» → «All-in-One» shows the same choices; a description «Базовая» or «Расширенная» had is
  now shown here too.
