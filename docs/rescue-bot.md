# The rescue bot

Русская версия: [rescue-bot.ru.md](rescue-bot.ru.md).

A second bot on the main server, with a token and a process of its own. It writes to the superadmins when the
main bot does not work, and does what used to take the console: shows the state and the log, restarts the main
bot, brings an earlier version back. The users' VPN depends on neither bot.

- [Connecting it](#connecting-it)
- [What it can do](#what-it-can-do)
- [When it writes by itself](#when-it-writes-by-itself)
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
- It is no help when the server has no network or is off: that takes the hoster's panel.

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
record and no log. The verbs the main bot may use: `configure`, `access`, `on`, `off`, `status`, `claim`, `wrong`, `test`.

There is one poll of Telegram. `409` (a second copy) and `429` (the limit) are waited out, a lost network does
not end the process. The [self-check](wizard.md) (`rescue`) and the host check ([host-state.md](host-state.md))
show its state.
