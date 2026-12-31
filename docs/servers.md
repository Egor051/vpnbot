# Servers: what is handed out through each one

[Русская версия](servers.ru.md)

**🛡 Админ-панель → 🧩 Протоколы и маршрутизация → 🔗 All-in-One → 🖥 Серверы** (also from the list
«🛰 Relay» and from a relay's card, «🖥 Выдача ключей»), superadmins only. One page for the main
server and one for each relay: which keys the bot hands out through it. The technical settings of a
relay — address, SSH, ports, agent — stay in «🛰 Relay» ([relay.md](relay.md)).

```
🖥 main (напрямую)
Ключей в подписках: 24 (подписок: 9), одиночных: 12

В подписках: ✅ да (скрыт в шаблонах: Базовая)
Одиночные ключи: всем
Протоколы: VLESS ✅  XHTTP ✅  Hysteria2 ✅
```

## The switches

They change only what is handed out. **No key is deleted**: switched back, everything is as it was,
byte for byte. Clients see the change at their next subscription update.

| Switch | Values |
|---|---|
| In subscriptions | «✅ да» — its keys are served and new subscriptions get them; «🚫 нет» — neither. «🔸 только уже выданные ключи» comes from the upgrade only, see [below](#the-upgrade) |
| Hidden in templates | for each [template](key-templates.md) apart: its subscriptions neither get nor show this server's keys |
| Single keys | everybody / admins only / nobody. AmneziaWG goes directly only, so it follows the page of main |
| Protocols | VLESS, XHTTP, Hysteria2 — for single keys and for subscriptions. A protocol switched off in «⚙️ Модули протоколов» is off everywhere (⛔) |

A switch that would leave the active subscriptions of some template with nothing is refused, and the
bot names the templates.

Switching a server on for subscriptions offers «➕ Добавить ключи в подписки»: subscriptions issued
earlier get the keys of this server their own template asks for (plan, TOTP, a background run).
Nothing else in them changes, their links do not either.

SOCKS5 and MTProto are not keys and are not concerned.

### Who asks the policy

The database is the only source: `server_policies` and `server_hidden_templates` (id 0 is main),
written by `services/servers.py` only. It is read by the creation of single keys and of
subscriptions — in the service, under the lock the key is written under, so a confirmation screen
opened before the switch is refused too — by the wizards (which offer only what can be issued), by
«🔄 Синхронизировать подписки с настройками» and «🔁 Применить к существующим», by the choice screen
«Выберите вид подписки» and by the subscription endpoint on every request.

The endpoint never serves an empty subscription: when the policy leaves nothing (a relay was
switched off or deleted), it serves the keys of the servers that are not closed, then whatever there
is, with a `WARNING` in the log.

## Closing a server

«🚫 Закрыть сервер и отозвать ключи»: everything, only subscriptions, or only single keys.

1. **The plan**: how many keys in subscriptions and single ones, how many people, and by name who
   would be left with no access at all. It also says which templates could no longer make a
   subscription, and warns when one independent way to the keys is left.
2. **TOTP** (`server_close`), then handing out is forbidden first. A key that is being issued at that
   very moment is waited for and revoked with the others.
3. **The revoking** goes through the same paths as revoking one key and synchronising a subscription,
   in the background, with progress in the same message. It goes on by itself after a restart of the
   bot. A key that could not be revoked is named in the report; «🔁 Доделать» does what is left.
4. **The report.**

The link of a subscription does not change and a subscription is never left empty: when all its keys
were on this server, it first gets those of its template on the other servers. When there are none,
it keeps the old keys and goes on being served, and the report names it. A subscription that is stopped
for now ([access-limits.md](access-limits.md)) gets nothing meanwhile: with keys on this server only it
keeps them, and «🔁 Доделать» moves it once it is back.

**«📨 Предложить замену»** after a closing sends the owners of the revoked single keys one message
with a button that creates a new key. The admin sees the text and the number of people first (TOTP
`broadcast`). One notice per closing: nobody gets it twice, even when the bot restarts half way.
There is nothing to offer while no server issues single keys to users, and the button says so.

**«▶️ Открыть снова»** hands out as before the closing: the switches keep their values. Revoked keys
do not come back; the bot offers to add new ones to the subscriptions.

### What closing does not do

The ports of the main server stay open. A key «через relay» can technically work directly when
somebody puts the main server's address into it by hand. Closing main for everybody but the relays
is not part of this section, and the page of main says so.

## The upgrade

Schema 52 moves the former switches here. What is served does not change:

| Before | Now |
|---|---|
| relay «в подписках» | In subscriptions: yes |
| relay not «в подписках», but with keys in subscriptions | «🔸 только уже выданные ключи»: served as before, no new ones |
| relay not «в подписках», without such keys | no |
| «👁 в базовых: нет», of a relay or of main | hidden in every template of the basic style |

The one difference is possible for a template whose style was changed without applying it to the
issued subscriptions: visibility now follows the template, not the style a subscription was made
with. The upgrade looks at the style of the subscriptions the template has.

The old buttons in the chat history («➕ Добавить в подписки», «➖ Убрать из подписок», «👁 В базовых»,
«👁 Основной сервер в базовых», «🙈 Скрыть из базовых подписок») open the page of the server and change
nothing.

Rolling back past schema 52 restores the database from the deploy's backup
([version-rollback.md](version-rollback.md)).

## Audit

`server_policy_changed` (values before and after), `server_closed`, `server_keys_revoked`,
`server_opened`, `server_notice_started`; the entity is `relay`, id 0 is main. The keys are audited
one by one as usual.
