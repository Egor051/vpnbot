# Safe reboot and the report after a boot

«🧙 Мастер настройки → 🔁 Безопасный ребут» reboots the main server only when it will come back,
and after every boot the bot reports what the host looks like.

🇷🇺 Russian version: [reboot.ru.md](reboot.ru.md)

An OS packages upgrade that leaves a reboot required (a new kernel, glibc, systemd) offers this mode with
the reasons: «📦 Пакеты ОС» and its notices ([packages.md](packages.md)). The relays reboot in their own
scheduled slot ([relay.md](relay.md#scheduled-reboot)).

## The gate

The mode `reboot` (helper `vpn-bot-wizard-reboot`, parameter `delay` 30–600 s, default 60;
TOTP `wizard_reboot`). Its plan is the gate, one item per check — a red one blocks:

| Check | Red | Yellow / green |
|---|---|---|
| `reboot_required` | — | `/var/run/reboot-required` with the packages that asked (yellow) — information only: a reboot the superadmin asks for is a reboot |
| `kernel` | — | the kernel GRUB boots next: `GRUB_DEFAULT` of `/etc/default/grub` (`saved` → `saved_entry` of `/boot/grub/grubenv`), resolved in `/boot/grub/grub.cfg` (titles, `$menuentry_id_option` ids, submenu paths `1>2`); no `grub.cfg` → `/boot/vmlinuz`. Unknown is yellow |
| `dkms` | AmneziaWG is used here (`awg0.conf`, `out-warp.conf`, the module loaded, or dkms knows it) and `dkms status` does not say amneziawg is `installed` for THAT kernel — awg0 and WARP would not come back ([«🔧 Собрать модуль AmneziaWG»](repair.md#the-amneziawg-module) first); dkms missing; the kernel unknown | AmneziaWG not used here, or the module installed for it |
| `busy` | another `vpn-bot-wizard-*` unit, `vpn-bot-deploy.service`, `vpn-relay-update.service`, the deploy lock `/run/vpn-bot-deploy.lock` held | nothing runs |
| `dpkg` | the dpkg lock is held (a package manager runs: a reboot leaves half-configured packages) | — |

apply checks the gate again, then arms a transient timer —
`systemd-run --unit=vpn-bot-wizard-<id>-reboot --on-active=<delay> … vpn-bot-wizard-reboot fire --run <id>` —
and writes `/var/lib/vpn-bot-wizard/reboot.json` (`armed`, the boot id, the kernel the gate expects, when it
fires). verify: the timer waits; the run ends «✅» with the time of the reboot. While it waits, the
launcher starts no other run (a `vpn-bot-wizard-*` unit is active), and the wizard's menu says so.

The timer's job (`fire`) takes the wizard's global lock and checks the gate once more: a run, a
deploy, dpkg or the module turned red in between → no reboot, `reboot.json` «aborted» with the reason,
and the bot tells every superadmin «🔁 Безопасный ребут #N не выполнен: …». Otherwise «fired» and
`systemctl reboot`. The reboot is the step itself, nothing of the network changes: no dead-man.

## The report after a boot

The read-only mode `postboot` (helper `vpn-bot-wizard-postboot`, no button). The bot keeps the boot id
it last reported (`schema_meta` `wizard_postboot_boot_id`); a new one (`/proc/sys/kernel/random/boot_id`)
starts a run once the host has been up 150 s (warp-failsafe judges at 75 s) and nothing else runs —
once per boot. A run the launcher cannot start counts as that boot's attempt (it is a failed
scheduled run, alerted to every superadmin once); a busy wizard is waited for. The very first
pass on a host only records the boot.

| Item | Red | Yellow | Green |
|---|---|---|---|
| `boot` | — | GRUB booted another kernel than the gate expected; a reboot is still required | the boot id, the kernel, the uptime |
| `ports` | — | the VPN port or the subscription's opened later than 90 s after the kernel's start, or is still closed | how many seconds it took (the VPN: the start of xray's unit as systemd has it; the subscription: its own «listening on» line in this boot's journal) |
| `module` | AmneziaWG used and `/sys/module/amneziawg` missing | no module for the newest kernel installed | loaded, or not used |
| `listeners`, `warp`, `warp:rule`, `warp:clients_nat`, `warp:egress`, `failed_units` | the self-check's own checks ([wizard.md](wizard.md#-самопроверка-read-only)): the listeners against the firewall set, WARP's table and rules against the intent, the egress of the proxies, failed units |||
| `egress` | the HOST's own way out (`ip -4 route get 1.1.1.1`, a route lookup) goes through `out-warp` — warp-failsafe's own criterion; no route | — | via the WAN |
| `failsafe` | warp-failsafe tore WARP down at this boot («reverting» in `journalctl -b -t warp-failsafe`) | enabled and nothing logged (yet) | «healthy», or WARP not deployed / the unit not enabled |
| `restarts` | a unit restarted ≥ 3 times since the boot (`NRestarts`) | restarted 1–2 times | no restart (the bot, its sidecars, the backends by their `.env` names, `awg-quick@awg0` / `@out-warp`, nginx) |

Who gets it: every superadmin. After «🔁 Безопасный ребут» — **always** (the safe reboot's run is
remembered, `wizard_reboot_pending`, and the report says «после безопасного ребута #N»). After any
other boot — the scheduled `even-day-reboot.timer` (days 5, 10, 15, 20, 25, 30 at 01:00 UTC), the
hoster, a crash — on a deviation only, or always, as «📨 Отчёт после загрузки» in the wizard's menu
says (`wizard_postboot_report`: `deviations`, the default, or `always`). Audit:
`wizard_postboot_policy_changed`.

## What takes the time at a boot

* **Emptying `/tmp`.** `systemd-tmpfiles-setup` deletes everything `/tmp` has gathered since the last boot, one file
  at a time and before the services start (measured on main: from 0.2 to 52 s). The one part of the project that left many files
  there was the tests' run of Phase 1: about 120 000 files and 1.5 GB each, and pytest keeps the last three. Now a test
  cleans up after itself at once, and `deploy.sh` removes the run's directory however the deploy ends
  ([deployment.md](deployment.md#the-memory-limit-of-the-phase-1-tests)).
* **The subscription's port.** It opens only after the process's imports
  ([subscription.md](subscription.md#start-to-bind-delay)): 21 s next to the bot's own start before; now they take a
  tenth of the CPU time.
* **Why there is no `StartupCPUWeight=`.** That weight holds only until systemd has worked off the jobs of the boot, and a
  `Type=simple` service is such a job only until its process is started. The imports come after that, at the normal
  weight. A server can be checked without changing anything: `systemd-analyze` shows the end of that phase, the report's item
  `ports` when the ports opened.
