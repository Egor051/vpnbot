# The rescue bot

Русская версия: [rescue-bot.ru.md](rescue-bot.ru.md).

A second bot on the main server, with a token and a process of its own. It writes to the superadmins when the
main bot does not work, and does what used to take the console: shows the state and the log, restarts the main
bot, brings an earlier version back. The users' VPN depends on neither bot.

- [Connecting it](#connecting-it)
- [What it can do](#what-it-can-do)
- [When it writes by itself](#when-it-writes-by-itself)
- [When the server itself is off](#when-the-server-itself-is-off)
- [Whom it answers](#whom-it-answers)
- [What it does not do](#what-it-does-not-do)
- [How it works](#how-it-works)

## Connecting it

«🛡 Админ-панель → 🛠 Обслуживание → 🛟 Бот-спасатель → ➕ Подключить»:

1. Make a second bot at @BotFather: `/newbot`, a name, an address.
2. Send its token to the main bot. The message is deleted at once, the token is checked (`getMe`), the main
   bot's own token is refused.
3. Open the rescue bot, press «Start» and come back to press «✅ Проверить»: a test message arrives.

Every superadmin has to press «Start»: a bot cannot write first. The same screen shows who has not yet.
«🔁 Заменить токен» and «⏹ Выключить» are there too. Connecting, replacing and switching off ask for the TOTP
code (`rescue_change`) when it is on.

After an update of the bot the feature is off; the bot offers it once.

## What it can do

| Button | What happens |
|---|---|
| «📊 Статус» | whether the main bot works and, if not, why; how many times in a row it fell; the version; the last update; disk, memory, network; the protocols' services |
| «📄 Лог» | a file: the last 400 lines of the unit's journal and the last 200 KB of `bot.log`. Both are needed: an error before the file log opens is in the journal only. Secrets are cut out |
| «🔄 Перезапустить бота» | a confirmation, a restart of `vpn-bot.service` only, up to 4 minutes of waiting for its answer |
| «↩️ Откатить версию» | the saved versions (`ROLLBACK_LIST=1`), a plan, a confirmation and `ROLLBACK_ARCHIVE=…` ([version-rollback.md](version-rollback.md)) in a unit of its own |

The list says what becomes of the database: 🟢 it stays, ⚠️ the old one comes back and everything written later
is lost. When the admin has TOTP, a rollback asks for the code from the app. Backup codes do not work here. A
code works once, in the two bots together: both ask one list before they take it, so even the same code sent to both at
the same moment works in one of them.
Wrong codes are counted together too: after five in a row, in one bot or in both, neither takes a code for 15 minutes, and the other superadmins are told. The code is checked against a copy of the secret. When that cannot be read, the rollback
is refused, never let through without a code.

A button belongs to one saved version and to what was said about its database. When either has changed since
the screen was shown, nothing begins, and the rescue bot asks to open the list again.

On a full disk the status, the logs and the alerts go on; a rollback does not begin, because the rescue bot could
not write down what it does.

A rollback brings the libraries back too: a `.venv` that is gone or damaged is built anew.

The buttons that change something live for 5 minutes and are signed (HMAC-SHA256): the signature is good for this
superadmin, in this message, at this time only. A forged button, one from another message or from an earlier run
of the rescue bot does nothing. The key is in the memory of the program on the main server alone: not on the
disk, not in a backup, not on a relay.

Presses and messages that piled up while the rescue bot
was down are not carried out after its start. While an update, a rollback, a run of the setup wizard or a
reboot goes, a restart and a rollback are refused with what goes. During a restart the rescue bot holds the locks
of the deploy and of the wizard itself, so an update does not begin in the middle; a rollback holds both until it is
over. «📊 Статус» and «📄 Лог» always work.

## When it writes by itself

The main bot notes every answer of Telegram in `/run/vpn-bot/heartbeat`, at most every 30 seconds. 3 minutes
after the last note, while nothing of the list above goes and the rescue bot itself is online: one message with the cause
and the buttons. When the bot answers again: one more, with how long it took.

That catches a bot that hangs while its unit counts as running. An ordinary update, a scheduled reboot and a
lost network make no message: the count starts anew after they end.

The cause comes from the unit and the last lines of its journal: stopped, hanging, out of memory or disk,
damaged libraries, an error in the program, the database, the token, the settings, a second copy. The line
itself is in the folded «Технические подробности».

## When the server itself is off

The rescue bot lives on the same server and cannot tell that it stopped. A relay abroad does: «🛡 Admin panel → 🛰
Relays → the relay → 🛟 Watch main → ✅ Switch on». It takes a connected rescue bot and an agent of version 22 or
later. The relay sends a test message first: when that does not arrive, the watch is not on and nothing stays on the
relay.

Once a minute the relay opens the main server's VPN port (`XRAY_PUBLIC_PORT`) and, when that is silent, its SSH ports
(`SSH_PORT` and 22). After five minutes in a row:

| What the relay sees | What it writes |
|---|---|
| nothing answers, and the relay's own network works (`vpn-relay-netcheck`) | "The main server has not answered": what to check at the hoster, and that the users have nothing to do |
| SSH answers, the VPN port does not | "The server works, but the VPN on it does not answer", with the button «📊 Status» |

One message with the duration comes when the server is back, one reminder after a day. A scheduled reboot is over in
less than five minutes. With two relays watching, each signs with its own name. A block of the server in Russia is
not seen here: the relay stands abroad and reaches the server. A relay in Russia cannot watch: it could not tell one
from the other.

The failover does not help when the server is off: every way leads to it ([failover.md](failover.md)). The message
says so: nothing was switched.

The relay only sends (`sendMessage`). One process reads, on the main server, so the buttons answer while that one
works; there are none under the message about a server that is off. A relay takes no command from Telegram.

The bot hands the rescue bot's token and the superadmins' ids to the relay on the agent's stdin. There they are in
`/etc/vpn-relay/watch.json` (`0600`, root), the counters in `/var/lib/vpn-relay/watch-state.json`. A new token,
another list of superadmins and another address of the server are passed on by the bot itself, at the latest within 30
minutes. «⏹ Switch off», disconnecting the rescue bot and detaching the agent delete the token on the relay. When the
relay does not answer then, the bot says that the token is still there. After «⏹ Switch off» it deletes it as soon as
the relay answers; a relay that was forgotten is out of its reach, and the token has to be revoked at @BotFather. An
agent that is connected again does not watch the server until you switch that on, on the relay's card.

Whoever gets root on such a relay gets the rescue bot's token: they can send messages in its name and read what is
written to it. They cannot pose as a superadmin or control the server, and their buttons restart and roll back
nothing: they have no signature ([above](#what-it-can-do)). Still, open no links in the rescue bot and type no
codes there when a message looks unusual; the token is revoked at @BotFather, and the new one, entered with
«🔁 Replace the token», reaches the relays by itself.

## Whom it answers

Superadmins only, in a private chat only. Anybody else gets no answer at all. The main bot sends the list, the
languages and the second factor: at once after a change, within 30 seconds at the latest. When a superadmin
switches TOTP on, the rescue bot hears of it first: until it has the secret, a rollback by this admin is refused.

When the rescue bot's program does not answer the main bot's question about a TOTP code, the main bot checks the
code by itself: a broken rescue bot does not lock it. The superadmins get one message about it, and the next one
only after the program has answered again and fails anew.

The TOTP reset from the console (`vpn-bot-totp-reset`) takes the secret away here too. «🚨 Компрометация» can
switch the rescue bot off and delete its token ([compromise.md](compromise.md)); the token itself is revoked at
@BotFather. Its files are in the full backup; after a restore the main bot switches it on by itself. When the restored token is another one, the running rescue
bot starts again with it. One token
on two servers does not work: Telegram gives the messages to one of them only, and the screen says so.

A stolen token of the rescue bot lets one send messages in its name and read what is written to it, but not
run anything on the server: only the program on the server does that, and only for superadmins. Nor can it slip a
superadmin an «✅ Ок» that really restarts the bot: there is nothing to sign it with. If the token may
have leaked, revoke it at @BotFather.

## What it does not do

- It runs no command that is sent to it: the buttons stand for a fixed list.
- It does not reset TOTP and does not change the main bot's token, settings or keys.
- It does not mend a damaged database: that comes back from a backup ([backup-restore.md](backup-restore.md)).
- It is no help when the server has no network or is off: that takes the hoster's panel. A
  [relay abroad](#when-the-server-itself-is-off) can tell you that it happened.

## How it works

`vpn-bot-rescue.service` runs `/usr/local/sbin/vpn-bot-rescue run` with the system's `python3` and the standard
library: no `.venv`, no database, no project code. Its memory limit is 64 MB. The unit has no tie to
`vpn-bot.service`, does not start without a token, and is installed with the bot and by every deploy, never enabled by either.
A deploy that changed its program restarts it where it runs; when it does not come back, that is a warning, and the
update of the main bot stays.

| Path | What it holds |
|---|---|
| `/etc/vpn-bot/rescue/bot.json` | the bot's token, id and name; the Bot API's address when `TELEGRAM_API_BASE` is set |
| `/etc/vpn-bot/rescue/admins.json` | ids, languages, whether the second factor is on, the number of the last code the main bot took |
| `/etc/vpn-bot/rescue/totp.json` | the TOTP secrets |
| `/var/lib/vpn-bot-rescue/steps.json` | the number of each admin's last code, the wrong codes in a row and the lock: one list for both bots |
| `/var/lib/vpn-bot-rescue/state.json` | the number of the last message, what was told, the rollback that runs |
| `/run/vpn-bot-rescue/status.json` | the last answer of Telegram and what is in the way |

All files are `0600`, owned by root. The token and the secrets reach the program on stdin and are in no audit
record and no log. The verbs the main bot may use: `configure`, `access`, `on`, `off`, `status`, `claim`, `wrong`,
`test`, `share` (the token for a relay that watches the server).

There is one poll of Telegram. `409` (a second copy) and `429` (the limit) are waited out, a lost network does
not end the process. The [self-check](wizard.md) (`rescue`) and the host check ([host-state.md](host-state.md))
show its state.
