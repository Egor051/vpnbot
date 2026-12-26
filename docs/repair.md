# «🔧 Починить»: repairs from the self-check

Русская версия: [repair.ru.md](repair.ru.md).

Under the report of «🩺 Самопроверка», under its daily alert and under the report after a boot there are buttons:
one for each thing that can be repaired in the red 🔴 and yellow 🟡 items. The report used to say what was wrong,
and the repair was done in the console.

- [What it looks like](#what-it-looks-like)
- [What each button repairs](#what-each-button-repairs)
- [Failed services](#failed-services)
- [The AmneziaWG module](#the-amneziawg-module)
- [What the bot does not do](#what-the-bot-does-not-do)
- [How it works](#how-it-works)

## What it looks like

A button shows a plan first: what will be done and what breaks meanwhile. Only «✅ Применить» changes the server
(TOTP when it is on). After the repair only that item is checked, and the same message shows the report again with
the item replaced by the fresh result and the buttons for the rest. The other checks do not run again: the whole
report is «🩺 Самопроверка».

One action, one confirmation. There is no «repair everything». The exception is the file permissions and the bot's
programs: both repairs are safe and, when both are needed, go with one button.

## What each button repairs

| Item | Button | What happens | Rollback |
|---|---|---|---|
| `failed_units`, a service of the bot | «▶️ Запустить …» | the failed mark goes, the service starts; if it does not come up — the last lines of its journal | not needed |
| `failed_units`, somebody else's | «ℹ️ Почему упал …» → «🧹 Снять пометку о сбое» | the mark only, nothing starts | not needed |
| `perms` | «🔧 Исправить права файлов» | the database — `vpn-bot-db-perms` (one outside `/opt/vpn-service/data` is named in the plan, and the file there has to be a database); `.env` loses the spare bits, belongs to root, its group follows the current model. The contents do not change | the previous permissions |
| `helpers` | «🔧 Переустановить программы бота» | the copies of the registry `OUT_OF_REPO_HELPERS` that differ or are missing are installed from the bot's version on the server. Files of the bot edited by hand — refused: [«⚠️ Что разошлось»](drift.md) first | the previous copies |
| `listeners` | «🧱 Привести файрвол в порядок» | `vpn-bot-ufw-apply` with its own dead-man: the SSH port stays open, a change of the policy without a confirmation is taken back by itself ([host-state.md](host-state.md)) | the helper's dead-man |
| `warp*`, `egress` | «📡 Поднять WARP заново» | the tunnel and its rules, through `warp-routes.service` only | WARP is stopped if it took the server's own traffic |
| `warp` (the split routes) | «📡 Восстановить split-маршруты» | the table is filled from the saved list, or emptied when the split is off; the bot does it itself | not needed |
| `disk` | «🧹 Освободить место» | a list with sizes, then: the systemd journal over 100 MiB (only while the server itself finds the space short), apt's downloaded packages, copies of the Xray and AWG configurations over the limit, the wizard's backups of configurations before the last 20 runs | none: the plan says so |
| `root_dir` | «🔧 Исправить права каталога /» | `/` is `0755 root:root` again, then the bot's failed services start | not needed |
| `module` | «🔧 Собрать модуль AmneziaWG» | the amneziawg kernel module is built (dkms) for the running kernel and for the newest one installed; missing kernel headers are installed from their package; a module that is not loaded is loaded and awg0 starts. No reboot | not needed |
| `legacy_env` | «🧹 Убрать старые строки из .env» | a run of «⚙️ Параметры»: the file is checked, saved, replaced, the bot restarts ([parameters.md](parameters.md)) | the previous `.env` |
| `netplan`, the old address in it | «🌐 Исправить адрес в netplan» | a run of «🌐 Смена IP»: the address and the gateway that work now are written for the next boot, the network is not touched ([ip-change.md](ip-change.md#a-static-netplan)) | the previous `/etc/netplan` |
| `cert*` | «🔐 Сертификат и DNS» | opens the screen | — |
| `core` | «⬆️ Xray / Hysteria2» | opens the screen | — |
| `reboot` | «🔁 Безопасный ребут» | its plan | — |

A port an unknown program listens on is closed from outside by the firewall, but the item `listeners` stays red
while the program listens there: the plan says so. Backups of the database are never deleted, the wizard's own
backups that hold it included.

## Failed services

Whose a service is, the server decides, not the bot:

- **the bot's** — from `deploy/managed-units.list`, the registry of `deploy.sh`, the files `deploy/*.service` and
  `*.timer`, the protocols' names in `.env`; nginx too. It can be started;
- **WARP's** — comes up only together with the routes, with one button;
- **protected** — SSH, `systemd-networkd`, `systemd-resolved`, `dbus`: the login and the network depend on them, so
  the bot does not restart them. An explanation and «🔁 Безопасный ребут»;
- **somebody else's** — everything else. The cause and the mark, no start.

`even-day-reboot.service` is never started: it reboots the server the moment it starts. Only its timer can be
managed. The journal lines reach the report without secrets.

## The AmneziaWG module

AmneziaWG and WARP run on a kernel module that dkms builds anew for every kernel. The item `module` is red when the
module is not loaded (neither works), and yellow when there is none for the newest kernel installed: after a reboot into
it they would not come up. So «🔁 Безопасный ребут» and the scheduled reboots stay out of such a kernel until the module
is built. It can be built ahead, on the running server: the tunnels are not touched.

The build takes a few minutes. If it fails, the message has the cause and nothing was restarted. This button does not
raise WARP: that has its own, together with the routes. A module that was not set up through dkms is not built.

## What the bot does not do

- No `awg-quick up` for `out-warp`: without the routes the tunnel would take the server's own traffic, SSH with it.
  If that is what a start came to, WARP is stopped at once; a tunnel the bot runs itself is switched off in the bot too.
- It does not switch on a WARP that is off in the bot.
- It does not run `netplan apply`, and it leaves an unusual netplan (several addresses, routes of one's own) as it is.
- It takes no commands: Telegram sends only the name of an action from the list and the name of a failed service.

## How it works

The wizard's mode `repair` (`vpn-bot-wizard-repair`) has the parameters `action`, of the fixed list
`REPAIR_ACTIONS` — `unit_start`, `unit_reset`, `perms`, `helpers`, `safe`, `ufw`, `warp_routes`, `warp_split`,
`disk`, `root_dir`, `awg_module`; `unit`, the name of a systemd unit; `origin`, the run whose report the button stood under.

The self-check writes into the event `item` what repairs it (`fix`) and, for the failed services, whose each is and
the last lines of its journal (`units`). The bot shows buttons by these fields only (`services/repair.py`) and takes
a press only when that report offers it; the helper checks everything again on the server. The check after a repair is
the self-check's own function. The report is put together along the chain of `origin`: the fresh items stand where
the old ones stood. When the first report is gone (pruned, or more than 30 repairs ago), the message says so and
offers a new self-check instead of calling the rest clean. An old report without these fields is shown without buttons.

Two parts are done by the bot's own WARP managers at the helper's request ([wizard.md](wizard.md)): the restart (or
the switching off) of a tunnel the bot owns, and the split routes.
