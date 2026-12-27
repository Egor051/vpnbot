# Without a console

🇷🇺 Russian version: [zero-cli.ru.md](zero-cli.ru.md).

The owner runs the bot, the main server and the relays from Telegram. This page says what is done where: in the
bot, in the rescue bot, and in the few cases that need a console.

- [What is done from the bot](#what-is-done-from-the-bot)
- [What the rescue bot does](#what-the-rescue-bot-does)
- [What stays in the console, and why](#what-stays-in-the-console-and-why)
- [What the bot never does](#what-the-bot-never-does)

## What is done from the bot

Everything starts at «🛡 Админ-панель». Each of these screens is at most three taps away, and each has a way back.

| The task | Where | More |
|---|---|---|
| Update the bot; update every server in a row | «🧙 Мастер настройки» → «⬆️ Обновить бота»; «⬆️ Обновить все серверы» | [fleet-update.md](fleet-update.md) |
| An update stopped: the server differs from the repository | under the report: «🔧 Привести», «➡️ Оставить как есть и обновить» | [drift.md](drift.md) |
| Go back to the previous version | «🧙 Мастер настройки» → «↩️ Откатить версию» | [version-rollback.md](version-rollback.md) |
| Find what is wrong and repair it | «🧙 Мастер настройки» → «🩺 Самопроверка», the buttons under the report: services, permissions, the firewall, WARP, disk space, the AmneziaWG module, the address in netplan | [repair.md](repair.md) |
| Change thresholds, intervals, terms | «⚙️ Параметры» | [parameters.md](parameters.md) |
| Add a relay | «🛰 Relay» → «➕ Добавить relay»: the address and root's password, or the bot's public key | [relay.md](relay.md) |
| Update, roll back or reboot a relay, add an SSH key to it, see who reaches it | «🛰 Relay» → the relay's page | [relay.md](relay.md) |
| Install a protocol, remove it, bring a removed one back | «🧩 Протоколы и маршрутизация» → «⚙️ Модули протоколов»: «📦 Установить», «🗑 Удалить с сервера», «↩️ Вернуть» | [protocol-install.md](protocol-install.md), [protocol-uninstall.md](protocol-uninstall.md) |
| Switch the subscription on and off | «🧩 Протоколы и маршрутизация» → «🔗 All-in-One» | [subscription.md](subscription.md) |
| The WARP tunnel | «🧩 Протоколы и маршрутизация» → «📡 WARP-туннель» | [warp.md](warp.md) |
| OS packages, an install that broke off included | «🧙 Мастер настройки» → «📦 Пакеты ОС», «🩹 Доделать» | [packages.md](packages.md) |
| Reboot the server | «🧙 Мастер настройки» → «🔁 Безопасный ребут» | [reboot.md](reboot.md) |
| The certificate and DNS, the site, the domain, the IP address | their items in «🧙 Мастер настройки» | [certificate.md](certificate.md), [domain-change.md](domain-change.md), [ip-change.md](ip-change.md) |
| REALITY's key, leaked secrets, the versions of Xray and Hysteria2 | their items in «🧙 Мастер настройки» | [reality-rotation.md](reality-rotation.md), [compromise.md](compromise.md), [core-update.md](core-update.md) |
| Backup and restore | «🧙 Мастер настройки» → «💾 Бэкап и восстановление» | [backup-restore.md](backup-restore.md) |
| The log of an action, a dump to look into | «📄 Лог» under any run; «🧙 Мастер настройки» → «📦 Диагностический дамп» | [wizard.md](wizard.md) |

A message about a failure answers three questions: what happened, what the server is like now, and which button to
press. The words of the programs themselves are in the folded «Технические подробности».

## What the rescue bot does

The [rescue bot](rescue-bot.md) is a second bot on the same server with a token of its own. It is for the time when
the main one does not answer and there is nothing to press in it. It is connected once: «🛠 Обслуживание» →
«🛟 Бот-спасатель». Without it a console is all that is left when the bot is down.

| What happened | What it does |
|---|---|
| The main bot fell, hangs or does not start | writes by itself, with the cause; «🔄 Перезапустить бота» |
| A new version does not work | «↩️ Откатить версию» (the TOTP code, when it is on) |
| It is not clear what is going on | «📊 Статус» and «📄 Лог»: a file with the service's journal, secrets cut out |
| The whole server does not answer | a relay abroad with «🛟 Следить за main» on writes |

A relay only tells: it cannot switch the server on. The hoster's panel does.

## What stays in the console, and why

| What | Why not the bot |
|---|---|
| The very first install of the main server: [`scripts/install.sh`](install.md) | there is no bot yet |
| The first install of AmneziaWG and MTProto | the bot has no installer for them: it has one for Xray, Hysteria2 and SOCKS5. AmneziaWG and MTProto that the bot removed come back with «↩️ Вернуть» |
| A server without a network or SSH: the console in the hoster's panel | nobody reaches such a server, neither the bot nor the rescue bot |
| The TOTP reset: `vpn-bot-totp-reset` ([wizard.md](wizard.md#totp)) | TOTP protects against whoever got hold of your Telegram. A reset button in Telegram would undo that |
| The secrets of `.env`: the bot's token, the MTProto secret | the bot neither shows nor takes secrets in «⚙️ Параметры». What it changes itself (REALITY's key and others) is in «🚨 Компрометация» |
| Settings somebody else made: a second REALITY inbound with a key of its own, a site outside `/etc/nginx`, a DNS zone the bot has no access to | only their author knows what is right in them. The bot names the file and the line |
| The line for the console when a relay is added | the spare way: when the server lets the bot in neither by password nor by key |
| A server where the bot does not run as root (`deploy/vpn-bot.nonroot.example.service`) | some actions are closed there on purpose, the administrator does them |

The bot's texts that still send to a console are listed with the reason in
[`i18n/console_allowed.txt`](../i18n/console_allowed.txt). A new one fails the test (`tests/test_no_console.py`), and
it cannot be put down «for later».

## What the bot never does

- It runs no commands or scripts sent in Telegram, not even for a superadmin with a TOTP code. Every action comes
  from a fixed list, and its parameters are checked twice: in the bot and on the server.
- It does not update servers or accept «Оставить как есть» without your tap.
- It keeps no passwords of servers: a new relay's password stays in memory for 15 minutes at most.
- It does not repair everything with one button: each action has its own plan, confirmation and way back.
