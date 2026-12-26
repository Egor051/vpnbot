# OS package updates from the bot

The bot checks the OS packages of the main server and of every managed relay every day, and installs
them when you say so — or by itself, security updates only, in a maintenance window. No shell on any
host: the deploy installs everything below on both roles.

Russian version: [packages.ru.md](packages.ru.md).

**By default the bot installs nothing by itself** and tells only [what is important](#notifications). What is
installed and what the bot writes about are two separate settings; the screen and its buttons work with any of
them.

## Where it is

Wizard → «📦 Пакеты ОС»: one line per host (main and each relay with an agent) — the updates by their
[labels](#the-labels) and the security ones among them, a broken apt source, unattended-upgrades, a reboot required, an upgrade that did not
finish, and how long ago it was checked — what went wrong last (⚠️: a run
that failed or whose end is unknown, a scheduled reboot that was skipped), the mode, the window and the level of the
notifications. «🔃 Обновить экран» reads it all again. A host's screen lists every package — its label, its name, `installed version → new version` and what the
update means for this host —, the red ones first, page by page; then the sources that did not answer, unattended-upgrades'
last runs and a reboot required (and why), with:

| Button | What it does |
|---|---|
| «⬆️ Всё» | `apt-get upgrade --with-new-pkgs`: every upgradable package; never removes a package (no `dist-upgrade`) |
| «⬆️ Всё, кроме 🔴» | 🟡 and 🟢 |
| «⬆️ Только 🟢» | what touches no running service |
| «⬆️ Только security» | the packages whose new version is published in a security archive (Ubuntu `-security`, Debian-Security) and that are installed now, with any label |
| «🔄 Проверить сейчас» | a fresh check (apt-get update): a relay — by its agent; main — a run of the wizard that only checks, with nothing to confirm |
| «🩹 Доделать» (after a run that broke off, or when dpkg has half-configured packages) | `dpkg --configure -a`, the dependencies ([below](#what-finish-it-does)), the pre-checks, then the upgrade again with the same scope |
| «🔁 Безопасный ребут» (main, when a reboot is required) | the wizard's [safe reboot](reboot.md) |
| «🤖 Скопировать для нейросети» | [a question about these packages](#the-question-for-a-neural-network), as a message and a `.txt` file |
| «⬆️ Все relay сразу» (in the menu) | every managed relay, ONE AT A TIME: the set, then the plan with [the order](#the-order-of-the-servers), then a report for each |
| «🏷 Метки» (in the menu) | [your own labels](#a-label-of-your-own) |
| «🔒 Security ставит: …» (in the menu) | [who installs the security updates](#who-installs-the-security-updates), Ubuntu or the bot |
| «🔔 Уведомления: …» (in the menu) | [what the bot writes about by itself](#notifications) |

Whatever a button leaves out (another label, a held package) stays in the list. A set that has nothing to
install has no button.

Before anything is installed comes **the plan**: on main the wizard's, on a relay the simulation its agent makes
(«✅ Установить» starts it). It says what is installed, what comes along with it, what is left out and why, and
how many packages stay.

Each start asks for TOTP when it is on: main's run is the wizard mode `packages` (TOTP `wizard_packages`
before the plan and again before «✅ Применить»), a relay's run is `packages_relay`, a change of the mode
or the window and a label of your own are `packages_settings`, who installs the security updates is
`packages_security`. The level of the notifications asks for no code.

## The labels

| Label | Which packages |
|---|---|
| 🔴 may cut the connection or needs a reboot | the kernel, amneziawg, the boot loader and the initramfs, `libc6`, `systemd` / `udev`, `dbus`, `openssh-server`, the network and the firewall (`netplan`, `nftables`, `iptables`, `ufw`, `iproute2` …) |
| 🟡 restarts services you need, or a new major version | `openssl` / `libssl`, `nginx`, `dante-server`, `sqlite3`, `python3*`, a package a running service has loaded, one that is new on the host, any change of the major version or the epoch |
| 🟢 | the rest |

The rules are in ONE place, `RISK_RULES` and `label()` of `scripts/vpn-pkg-update`, each with its reason; main
and the relays run the same script, and the bot shows what it said. A package has every reason that holds for
it, and the highest label of them.

- **An unknown package with a new major version is never 🟢.** The major version is the first number of the
  upstream version (for `0.x` — the second one); an epoch is the `1:` before it. A package whose version is a date
  (`tzdata`, `ca-certificates`) has no major version.
- **«A running service has it loaded»** is read from the host: the libraries mapped by the processes of the running
  units, and the packages those files belong to. So the same library can be 🟢 on one server and 🟡 on another.

### A label of your own

«🏷 Метки» → «➕ Задать метку пакету» (or a package already in the list): 🔴 / 🟡 / 🟢 or «↩️ По правилам». It
holds for every server (at most 40 packages), shows on the screens at once and goes with each request to a
relay; the reason then says that the label is yours. A change of the major version or the epoch stays at least 🟡
whatever you set.

### What goes together

For every set but «Всё» the packages outside it are pinned to their installed versions for this run
(`apt_preferences` of its own file, nothing under `/etc/apt`), and apt itself decides what cannot be upgraded
without them. So a 🟢 package that needs a new 🔴 one is **left out together with its group and named in the
plan** («Отложены: … Им нужны …»); it is never installed silently, and nothing is removed. A new package that a
chosen one needs is installed and named («Придут вместе с ними»), unless its label is above the set's.

### The order of the servers

[The update of all servers](fleet-update.md) goes in the same order; no OS packages are installed while it runs.

- A relay abroad through which nobody else goes is first, then the others, the one that carries the others'
  traffic last, and main after all of them.
- After each relay, while others wait, the bot checks that traffic still passes through it (the check the
  [failover](failover.md) makes), 6 times over 3 minutes. If it passed before the upgrade and no longer does, **the
  queue stops**, and the report says how many relays were not upgraded.
- «⬆️ Всё» or «⬆️ Только security» on main with 🔴 packages in it, while a relay still waits for its own 🔴 ones,
  shows «⬆️ Сначала relay» first; «➡️ Всё равно main» goes on. After the last relay the report has «⬆️ Теперь main».

### The question for a neural network

«🤖 Скопировать для нейросети» gives a ready question: what may break and how to check it, the OS and the kernel,
the server's role, the running services with their versions and the packages `old → new` with labels. A
message holds the beginning to copy, the file holds everything. It has **no addresses, domains, tokens or names
of people**: it is built from known fields only, a name that does not look like a package or a version is left
out, and services that belong neither to the OS nor to this project are only counted.

## The daily check

`vpn-pkg-check.timer` (20 min after a boot, then daily with a random delay of up to 2 h; both roles)
runs `vpn-pkg-update check --refresh`: `apt-get update`, then a SIMULATED upgrade
(`apt-get -s --with-new-pkgs upgrade`, without the dpkg lock — a running unattended-upgrades does not
fail it). It never installs anything. The result is `/var/lib/vpn-pkg-update/check.json` (`0644`):

- the packages, each `security` (the candidate is in a security archive of the distribution itself: `Ubuntu`
  `*-security`, `UbuntuESM` / `UbuntuESMApps`, `Debian-Security`; a third-party source is never one, whatever its
  name says), `kernel` (`linux-image-*`,
  `-modules-*`, `-headers-*` and the metapackages) or other, with its label and the reasons; kept-back and held packages;
- the OS's name, the running services and their versions — for the question above;
- **a source that does not work is a line of its own**: `Err:` / `Failed to fetch` / a GPG error / no
  Release file — the main server's packagecloud `speedtest-cli` source answering 403, say. The other
  sources still count, and the check is not failed by it; only a check that reached no source at all
  says the lists may be old;
- unattended-upgrades: installed, enabled (`APT::Periodic::Unattended-Upgrade`, and `APT::Periodic::Enable` not
  `"0"`), its last runs and what
  they installed (its log);
- a reboot already required (`/var/run/reboot-required` + `.pkgs`) and why: **kernel**, **glibc**
  (`libc6` — an upgraded glibc has degraded systemd until the reboot here before), **systemd**, **dbus**;
- the newest installed kernel against the running one and, where amneziawg is used (awg0, out-warp /
  WARP), its DKMS state for the new kernel.

Main's check is read by the bot; a relay's few facts come in its agent's `status` (`packages`, agent 14)
and the full list on «🔄 Проверить сейчас» / `pkg-check`. A fresh check of a relay goes into the bot's
database at once, only as the packages part of its status; a poll that brings an older check
(`checked_at`) never replaces it.

**A run makes the check again at its end** (without `apt-get update`: the lists are fresh), so the numbers
after an upgrade are what is left, and a reboot required is seen at once. If that check fails, the run's
verdict stays as it is. After a relay's report the bot takes the new summary itself.

## The modes

| Mode | What happens |
|---|---|
| `вручную` (default) | the bot installs nothing by itself |
| `security — сам, в окне` | security updates are installed by the bot in the window (any hour, length 1, 2, 3, 4 or 6 h; default 03:00–05:00 UTC), once a day per host — main through the wizard, the relays one at a time (each starts only while the window is open and the mode is still this one; the ones left when it closes go in the next window). **Where Ubuntu installs them, this mode does nothing**, and the screens say so: «ничего не делает: security ставит Ubuntu» ([who installs them](#who-installs-the-security-updates)) |

The modes `выкл`, `только уведомлять` and `по подтверждению` of earlier versions read as `вручную`: what they
differed in is the level of the [notifications](#notifications) now.

«🔧 Окно обновлений» is a list of starts in the bot's [time zone](timezone.md); the window itself is kept in
UTC. One into which the scheduled reboot of any server falls is not accepted, and the nearest free one is
offered: [the window and the reboots](timezone.md#the-window-and-the-reboots).

### Notifications

«🔔 Уведомления» on the packages screen: what the bot writes about by itself, whatever the mode is and whoever
installs the security updates. A superadmin changes it, without a TOTP code; the change is audited.

| Level | What comes |
|---|---|
| 🔔 Все | everything, at once |
| 📋 Сводка раз в день | what is important — at once; the rest — in one message about all servers, in the morning (from 09:00 in the bot's [time zone](timezone.md)) and only when something changed |
| ❗ Только важное (default) | only what is important |
| 🔕 Выключены | nothing |

| Important | The rest |
|---|---|
| an installation the bot started failed, or did not start | a new set of updates (a set = its packages and versions) |
| its result is unknown | a reboot is required |
| no traffic passes through the relay after it | the bot installed security updates |
| a report of a failure was wrong (it is corrected) | the check before an installation has remarks, though there is nothing to install |
| a scheduled reboot was skipped because the packages are not finished | a relay that could not be reached got the choice of who installs the security updates |
| a reboot is blocked: amneziawg is not built for the new kernel | |
| a server gives the security updates back to Ubuntu in two days, or has given them back | |

- **The level is `❗ Только важное` after an update from an earlier version too.** `🔔 Все` is only ever chosen.
- **A run you started always reports**, in its own message, at every level.
- **What a level kept quiet counts as shown.** A louder level brings nothing old: the state itself is on the
  packages screen, where a failure and a skipped reboot stand with ⚠️ until the next run goes well (with `🔕` that is
  the only place).
- **The list that is left after an installation is not news**: it is shorter only because something was installed.
- Each piece of news comes once (`schema_meta` `packages_notice`, `packages_told`), also across a restart of the
  bot. It counts as told only when at least one admin received it: while Telegram is down it is kept, and goes
  out at a later pass (every 10 minutes) with the time it happened.
- Under every message: what can be done about it, «🔔 Настроить» and, in the last row, «✅ Ок» (deletes the message).

### The scheduled reboot

A window that meets it is not accepted, but a run started by hand, or one that takes longer, still can.
So on main `even-day-reboot.service` asks the engine first (`ExecCondition=/usr/local/sbin/vpn-pkg-update
reboot-guard`, the drop-in `even-day-reboot.service.d/10-vpn-bot-guard.conf`, installed by the deploy): while
an upgrade runs (run.json says `running` and its process is alive, or `starting` for under 10 minutes) or
another package manager holds the dpkg lock, or the last upgrade broke off, or `dpkg --audit` is not
empty, that reboot is **skipped** — systemd logs a failed condition,
not an error — and the next slot is five days later (`Persistent=false`). A reboot in the middle of dpkg
would leave half-configured packages. It is skipped as well while the newest installed kernel is not the
running one and amneziawg, where it is used, is not installed by DKMS for it: awg0 and WARP would not come
back. That is asked at the slot, not read from the last report: once «🔧 Собрать модуль AmneziaWG» has built
the module, the next slot reboots. A relay's slot asks the same engine
([relay.md](relay.md#scheduled-reboot)). Check: `systemctl cat even-day-reboot.service` shows the
`ExecCondition=` line; `journalctl -u even-day-reboot.service` shows a skipped run with its reason. A reboot skipped because the
packages are not finished is told to the superadmins once, with «🩹 Доделать»
(`/var/lib/vpn-pkg-update/reboot-skip.json`), at every [level](#notifications) but `🔕`; one that is skipped for the
kernel is told as a blocked reboot.

### unattended-upgrades

Where unattended-upgrades is **enabled**, it installs the security updates itself, daily — the bot does
not race it: the automatic security run of `security — сам, в окне` is skipped on that host. What it
installed is shown (its log), and the reboot it leaves required is caught like any other: one notice per
set of reasons. A run started by hand still works there: if unattended-upgrades holds the dpkg lock at
that moment, the run is refused with that reason (or waits for it, `DPkg::Lock::Timeout=120`).

## Who installs the security updates

One of the two, on every server: **Ubuntu** (`unattended-upgrades`, daily, at a time of its own — the
default, nothing changes until you choose) or **the bot** (in the maintenance window, one server at a time,
with a report). «📦 Пакеты ОС» → «🔒 Security ставит: …» shows who does it now, a line per server, and has
the button that changes it: the plan → TOTP (`packages_security`) → the change in the background → a line
per server in the same message.

**What changes on a server** is ONE file of the bot's own, `/etc/apt/apt.conf.d/99vpn-bot-security`, with
`APT::Periodic::Unattended-Upgrade "0"`. The package `unattended-upgrades` stays, its files are not touched,
and apt's daily refresh of the lists goes on. No package owns the file and it is not a file of the release,
so neither an upgrade of the package nor a deploy resets the choice. Back to Ubuntu: the file is removed.
After writing it the program asks apt what is in force; when another file outranks ours, ours is taken away
again and the change is reported as failed.

**A relay that cannot be reached** shows «⏳ ждёт» and gets the choice as soon as it answers, also after a restart of the bot. One with an older agent (below 20) shows «⬆️ сначала обновите агент
relay» and gets it after «⬆️ Обновить агент». A relay added later takes the choice over. One that
refused is asked again a day later; main is changed again only by you.

**While the bot installs:**

- the mode is «security — сам, в окне» whatever is stored; changing it is refused until Ubuntu has the updates
  back, and then the stored one is in force again;
- what it installs without asking is a setting of its own, by [labels](#the-labels): «🟢 🟡 🔴», «🟢 🟡»
  (the default) or «🟢». The rest is only told, with «⬆️ Только security» for you to press. A package whose
  group needs a higher label waits with it ([what goes together](#what-goes-together));
- a run that finds nothing to install says nothing, and is not repeated until the updates change; one that
  installed something is reported as the [level](#notifications) says, on main as well. With `🔕` a failed one is not
  told either: the screen warns of that when you choose it.

### The guard on the server itself

So that nobody forgets them: `vpn-pkg-security.timer` (every 6 hours, both roles) runs without the bot. While
the bot installs the security updates, the server **gives them back to Ubuntu by itself** when

- some wait and no security update was installed for 7 days — by anybody, 🔴 ones included; or
- there was no usable check of the packages for 7 days, so nobody knows what waits.

The bot reminds you two days before («⏰ …»), and tells you when it happened, as soon as it reads that server (at
every [level](#notifications) but `🔕`). It does not take the updates again on its own: only a new «🤖 Поручить боту заново» does. The
guard is a program of its own (`scripts/vpn-pkg-security`) that needs only the daily check's result, so
it works also after a rollback to a version of the bot that knows nothing about this choice, and on a relay
whose bot is gone. Uninstalling a relay, or taking its agent off the bot, gives the updates back to Ubuntu at once.

**The host check** ([host-state.md](host-state.md#who-installs-the-security-updates-family-security)) knows the
choice: it says who installs them, and a `WARN` when the file, the choice and what apt does do not fit together.
It never stops a deploy.

## A run

The engine is ONE script, `scripts/vpn-pkg-update` (`/usr/local/sbin`), on both roles. Before anything:

- **the dpkg lock** (`/var/lib/dpkg/lock-frontend`, `lock`) — held by another package manager (named:
  unattended-upgrades, apt …): refused;
- **`dpkg --audit`** — packages half-installed or half-configured: refused («🩹 Доделать»
  [puts them in order](#what-finish-it-does) first);
- **free space** — at least 500 MiB on `/`, and 150 MiB on `/boot` when the chosen scope installs a kernel: refused;
- **held packages** — left as they are, and listed;
- **a relay's network** — the agent asks [THE network check](relay.md#when-the-relays-network-is-broken)
  first: `dns` / `egress` refuse the run with the same reasons an update gives, before anything changes.
  An update of the relay running refuses it too (`busy`).

Then, in a unit of its own (main: the wizard's `vpn-bot-wizard-<run>`; a relay: `vpn-pkg-update.service`
via `systemd-run`) — needrestart may restart the bot or the agent's connection, the run goes on:

- `apt-get update`, the simulation again, the set's packages ([what goes together](#what-goes-together));
- `DEBIAN_FRONTEND=noninteractive`, `--force-confdef --force-confold` (and `UCF_FORCE_CONFFOLD`): **a
  conffile you changed keeps your version**; the package's is left next to it as `.dpkg-dist` /
  `.ucf-dist` and **listed in the report**;
- needrestart's dpkg hook is suspended for the run (`NEEDRESTART_SUSPEND`), then `needrestart -b -r l`
  lists the services on old libraries and the run restarts them itself — **never** dbus, `systemd-*`,
  `user@`, getty, its own unit or the bot's long operations; `vpn-bot.service` last. The ones not
  restarted wait for a reboot (said in the report);
- the output streams into `/var/lib/vpn-pkg-update/run.log` (at most 8 MiB; the last lines in
  `run.json`). Its steps (`repair`, `preflight`, `update`, `upgrade`, `restart`, `after`, `recheck`) and the
  count of packages are shown in the [one progress view](wizard.md#progress-one-view) — on main, on a relay,
  and for several relays in one message; an agent older than these fields is shown the same way, as the one step «Upgrading the packages».

`vpn-pkg-update` answers in English and puts a code with its arguments beside every text (`msg` / `args`,
[docs/relay.md](relay.md#the-agent-vpn-relay-agent)); the bot shows the phrase in its own language, and
apt's own output goes into «Технические подробности».

The report: the packages set up, the ones left out because of what they need, the conffiles kept, the services restarted (a failed restart: red),
a unit that failed since the run and did not fail before (red), `systemctl --failed`,
`systemctl is-system-running`, a reboot required and why, the new kernel and its amneziawg module.
**apt has no undo:** a failed run is reported as failed with its cause (`apt_failed`, the dpkg lock …),
nothing is rolled back.

### A run that broke off

- **Every end is written.** An exception in the engine is a verdict: `run.json` gets `state=failed`,
  `reason=crashed`, the step (`failed_step`) and the message; `systemctl stop` gives `reason=stopped`. The
  packages set up so far are in `installed` as they come, not only at the end.
- **A unit that is gone is not believed at once.** The upgrade may be upgrading systemd itself: for a while
  `systemctl is-active` answers with an error, `unknown` or nothing. Only `inactive` or `failed` counts, only
  when the process in `run.json` does not live, and only after 3 answers in a row over at least 60 seconds.
  The same holds for a relay's own update and for main's wizard.
- **The report of a broken run** says the step, how many packages were done of how many, why the unit
  ended (killed for memory, a signal, a time limit, a reboot of the host) and the last lines of the log.
- **A verdict that comes after «не удалось»** corrects the same message and is written to the audit
  (`corrected`). The relay is asked for 30 more minutes, longer while its upgrade's process lives.
- «🩹 Доделать» stands under such a report, on the host's screen and in the notice of a skipped reboot. It is
  also wherever half-configured packages stopped something else: under a relay's plan that they block and
  under the result of any wizard run on main. A relay needs agent 16 for it.
- **No traffic through a relay after its upgrade**: the report has «🛰 Страница relay».

#### What «Finish it» does

1. `dpkg --configure -a`: the packages that were unpacked and not set up.
2. If packages still conflict with each other — `apt-get -f install`, **simulated first**. When it only installs or sets up,
   it runs at once.
3. When apt wants to **remove** packages, nothing is done. The report lists them and asks separately: «🗑 Удалить их и
   доделать». The answer is good for exactly the list that was shown: if apt wants something else by then, it stops and
   asks again.
4. **Never removed**, with any answer: packages with the 🔴 label, Python, and what the bot's own services run on. Then
   the bot says which package it is and that it cannot help here.

On a relay the question about the removal needs agent 24; an older one says «⬆️ Обновить агент».

### A new kernel and amneziawg

awg0 and out-warp (WARP) live on the amneziawg kernel module, built by DKMS. Before any reboot into a
new kernel, its DKMS state is checked: not `installed` for it — **the reboot is blocked**, with the reason
and «🩺 Самопроверка», which has «🔧 Собрать модуль AmneziaWG» under it ([repair.md](repair.md#the-amneziawg-module)). The safe reboot's own gate refuses it too (it checks the
kernel GRUB boots next).

### After the run

A reboot required (`/var/run/reboot-required` + `.pkgs`) is on the screen with its reasons, and told as the
[level](#notifications) says, with «🔁 Безопасный
ребут» on main ([reboot.md](reboot.md): the preflight, the drain, the report after the boot). A relay is
not rebooted by this screen: it reboots in its scheduled slot ([relay.md](relay.md#scheduled-reboot)),
which waits while `vpn-pkg-update.service` runs.

## The relays

- Agent 14: `pkg-check [refresh=1]`, `pkg-upgrade scope=security|all`, `pkg-status`; `status` carries
  the check's summary (`packages`) and `vpn-pkg-check.timer`. An older agent: «⬆️ Обновить агент».
  Agent 16: `pkg-upgrade … repair=1`, and `pkg-status` with `alive` (the process lives) and `end` (why the
  unit ended). Agent 19: the labels — `pkg-plan scope=…`, the sets `nored` and `green`, `risk=…` (your own
  labels) in each request, `risks` in the summary. A relay with an older agent shows its packages without
  labels and has only «⬆️ Всё» and «⬆️ Только security». Agent 20: `pkg-security owner=bot|ubuntu choice=N`, the
  sets `security-nored` and `security-green` (the automatic runs'), `security` and `security_risks` in the summary.
- The bot follows `pkg-status` with the [tracked operations](relay.md#when-the-connection-drops-during-an-update)
  mechanism: across a lost connection and the bot's own restart (the same message is edited, or a new one
  is sent). A run never confirmed, or a unit gone without a verdict, is reported as such.
- «All relays» go one at a time: a relay that refuses (`dns`, `egress`, the dpkg lock …) is reported and
  the next one goes on. One chain at a time, the window's own included.
- **While a relay is upgraded**, another start shows which one it is and who waits, and offers «➕ В
  очередь». A relay stands in the queue once (with the wider set of the two, and the bot says which one that
  is), and the one the others' traffic goes through is always last. The queue is stored with the operation that is followed,
  so a restart of the bot goes on with it, also when it stopped between two relays. A start that is refused
  after «запускается» puts its reason in that message.
- A relay whose state is not known — still upgrading after 3 hours, or unreachable for 30 minutes after
  the start — is told once and holds the queue. The bot asks on every 5 minutes; the next relay starts when
  this one has ended, or answers that it knows no such run, or its agent is removed from the bot. A day
  later the queue is dropped, and the report says how many relays were not upgraded.

## Audit

`packages_settings_changed` (the mode, the window, the level of the notifications), `packages_security_changed` (who installs the security updates),
`packages_security_auto` (what the bot installs without asking), `relay_packages_security` (the choice brought to
a relay, or refused by it), `packages_label_changed`, `relay_packages_upgrade` (started or refused, with the reason),
`relay_packages_done` (the verdict; `corrected` — one that came after «failed»), `relay_packages_queued`,
`relay_packages_stopped` (no traffic passed after an upgrade), and the wizard's own records of main's runs.

## Turning it off, rolling it back

- **The behaviour:** the mode «вручную» (the default) — no automatic run; «🔕» — no notice. The daily check
  still runs; it only reads (apt-get update and a simulation).
- **The security updates:** «🔒 Security ставит: бот» → «↩️ Вернуть Ubuntu» — before a rollback of the code, if the
  bot installs them. Forgotten: the guard of each server gives them back within 7 days, or at once by hand,
  `sudo vpn-pkg-security set --owner ubuntu --choice $(date +%s)`.
- **The code:** revert the commit and redeploy. The bot no longer shows the screen and ignores
  `schema_meta` `packages_settings`, `packages_risk`, `packages_security` and `packages_told`. A version that has the
  screen but not the levels reads the mode «вручную» as «выкл» and installs nothing by itself. The files the deploy installed stay on the host
  (`vpn-pkg-check.service` / `.timer`, `vpn-pkg-security.service` / `.timer`, `vpn-pkg-update`, `vpn-pkg-security`,
  `vpn-bot-wizard-packages`): Phase 1 lists them
  as unaccounted (a `WARN`, never fatal, [host-state.md](host-state.md#files-nothing-accounts-for)), and
  the timer keeps its read-only daily check until they are retired (`class absent` entries).
- Installed packages stay installed: apt has no undo.
