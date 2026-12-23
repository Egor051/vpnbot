# Subscription and key templates

What an all-in-one subscription holds and what the client calls its keys used to be fixed in the
code («Базовая» / «Расширенная»). They are now templates the superadmin edits in the bot; the two
old kinds are the two built-in templates, and a subscription made from them is served byte for byte
as before.

Russian version: [key-templates.ru.md](key-templates.ru.md).

**Nothing changes until the admin changes it.** After the deploy there are only the two built-ins
(«Расширенная» the default), every issued subscription belongs to the built-in of its kind, every
single key keeps its name, and «Создать ключ» looks exactly as before.

## Where it is

Admin panel → «🔗 All-in-One» → «🧩 Шаблоны подписок и ключей» (SUPERADMIN, with
`SUBSCRIPTION_ENABLED=true`):

| Screen | What it does |
|---|---|
| the list | every template (⭐ the default, 🔒 a built-in, the number of active subscriptions), «➕ Новый шаблон» (a copy of the default), «🔤 Плейсхолдеры», «🔑 Одиночные ключи» |
| a template | its style, who sees it, the members in order, **the names a sample key of each member gets now** (with the relays «в подписках» now); rename, description, members, style, who sees it, «⭐ по умолчанию», copy, «🔁 Применить к существующим (N)», «↪️ Перенести подписки (N)», delete |
| «🧱 Состав» | add a member (the key, then the route), move it up / down, give it a name template or back to the style's name, remove it |

## A template

A template is a name, a description, a **style** (basic / extended) and an ordered list of
**members**. A member is:

* a key: VLESS TCP, XHTTP base / multi / antisib, Hysteria2;
* a route: **напрямую** (main), **через relay X** (that relay only), or **через каждый relay «в
  подписках»** (one copy per relay that is enabled and «в подписках», at the place of the first such
  member — what the built-ins do), **через любой внутренний relay** / **через любой внешний relay**
  (the same, only for the relays of that role, [relay-roles.md](relay-roles.md); a relay without a
  role belongs to neither, and a changed role reaches issued subscriptions through «🔁 Применить к
  существующим»);
* a **name template**, or none: then the key is named by the style's rule, exactly as a key of the
  built-in of that style.

The order of the members is the order the client lists the profiles in. A relay gives a subscription
members only while it is enabled and «в подписках», pinned ones included: the relay card's
«Добавить в подписки» / «Убрать из подписок» ([relay.md](relay.md)) adds or removes the members each
subscription's own template routes through that relay — and adds nothing to a subscription whose
template has none.

The **style** is what a subscription made from the template is: a basic one hides a server switched
out of «👁 в базовых» (the PR-3 alert's «скрыть сервер из базовых подписок» works on templates as on
the built-ins) and shows no colour legend; a member without a name template is named by that kind's
rule.

The two built-ins keep their members, names and style; only their description and who sees them
change. A copy of a built-in serves exactly what the built-in serves until a member is named.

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
| `{mark}` | the member's colour circle (🟢🟡🟠🔴) |
| `{n}` | the key's number in the subscription (not in a single key) |
| `{label}` | the key's internal label |
| your own | «🔤 Плейсхолдеры»: a name and a value (text or emoji), optionally a value of its own per server (`main` or a relay's name) |

Everything is checked **when the template is saved**, never when a key is issued: more than 40
members, an unknown placeholder, `{n}` in a single key, `{rand:N}` out of range, unbalanced braces, control characters,
and the name a sample key gets on every server the member can be on — at most 64 characters and at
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
pick that would hold a key now (the default first; a member through a relay counts only while that
relay is enabled and «в подписках»): while only the built-ins are offered the screen is
today's kind choice; an admin's own template adds a button with its name and its description under the
built-ins. A replayed button of a template the user may not pick is refused. The subscription's card
shows the name of the admin's template it was made from.

## A change of a template in use

Issued subscriptions are **never changed automatically**:

* a change of the **members** reaches them only through «🔁 Применить к существующим (N)»: a dry-run
  plan first (per subscription: the keys to create `+`, to revoke `−`), then «✅ Выполнить» — TOTP
  `key_templates_apply`, run in the background with the All-in-One progress message and report (one
  bulk run at a time, shared with «🔗 All-in-One» and the relay card). Each subscription changes
  atomically through `KeyBundleService` — a key that cannot be created rolls back what was created
  for that subscription, which stays as it was, and the others go on; the report lists the failures,
  a re-run finishes them;
* a change of the **names or the order** of the keys they already have reaches them at their next
  subscription update — the save asks first («Изменятся имена… Сохранить?»). Removing a member counts:
  until «Применить» its key is still served, last and under the kind's name;
* «🔗 All-in-One» → every subscription to basic / extended puts them on that built-in template, also
  the ones made from a template of the same kind;
* a template with active subscriptions cannot be deleted: «↪️ Перенести подписки» moves them to
  another template (the same plan and per-subscription apply). A revoked subscription does not pin a
  template: it goes back to the built-in of its kind when the template is deleted. The default and the
  built-ins cannot be deleted.

Every change is in the audit log (`key_template_*`, `key_placeholder_*`, `key_single_type_saved`).

## Storage

Schema v49: the table `bundle_templates` (the two built-ins are seeded), `key_bundles.template_id`
(ON DELETE RESTRICT; every existing subscription gets the built-in of its kind) and
`vpn_keys.name_rand` (every existing key gets one). The placeholders and the single key types are two
`schema_meta` values. The subscription endpoint reads the template and the placeholders in the same
pass as the bundle; the deploy restarts `vpn-bot-subscription` with the bot.

## Rollback

A template is undone in the bot: move its subscriptions back to a built-in and delete it. Nothing of
this needs a version rollback; one to a release before v49 is a lower schema, so it restores the
database of that release's deploy backup ([version-rollback.md](version-rollback.md)) — with
everything written after it.

## After the deploy

* «🧩 Шаблоны» lists «Базовая» and «⭐ Расширенная» with the number of their subscriptions;
* a built-in's preview shows today's names; an existing subscription's link serves the same profiles
  under the same names as before;
* «Создать ключ» → «All-in-One» shows the same two choices as before.
