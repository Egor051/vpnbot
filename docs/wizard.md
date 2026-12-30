# The setup wizard and the TOTP second factor

The admin panel has two new sections, both **SUPERADMIN only**:

* **🧙 Мастер настройки** (setup wizard) — fixed, root-owned helper modes that run
  in their own systemd unit: a plan first, then apply → verify → rollback on failure.
* **🔐 Безопасность** (security) — the superadmin's TOTP second factor, asked before
  dangerous actions.

🇷🇺 Russian version: [wizard.ru.md](wizard.ru.md)

## What the bot can and cannot do

What is done from the bot, what the [rescue bot](rescue-bot.md) does, and what stays in the console and why is one
page: [zero-cli.md](zero-cli.md). In short, the console is left with the first install of the server, a server without
a network or SSH, the TOTP reset and the secrets of `.env`.

What the bot cannot do, on purpose:

- run a command or a script sent in Telegram, not even for a superadmin with a TOTP code;
- repair everything with one button, update servers or accept a difference without your tap;
- reset TOTP or show a secret;
- switch on a server that does not answer: that is the hoster's panel.

The bot never runs a command it was given and has no "shell" button. A mode is a fixed
set of helpers in [`scripts/wizard/`](../scripts/wizard/), installed to
`/usr/local/sbin` by `deploy.sh` (`OUT_OF_REPO_HELPERS`, policy `required`) and, on a
fresh host, by `scripts/install.sh` (`INSTALL_HELPERS`, the same files, rolled back with
the rest of a failed install):

| Installed helper | Role |
|---|---|
| `vpn-bot-wizard` | The only entry point the bot may call: `launch --mode M --run N --phase plan\|execute [--param k=v]...` |
| `vpn-bot-wizard-lib` | The shared library (mode table, status file, log, redaction, dead-man, backups) |
| `vpn-bot-wizard-selfcheck` | Mode «Самопроверка» |
| `vpn-bot-wizard-dump` | Mode «Диагностический дамп» |
| `vpn-bot-wizard-update` | Mode «Обновить бота» |
| `vpn-bot-wizard-cert` | Mode «Сертификат» (issue / renew / adopt / deploy through `vpn-bot-cert`, [certificate.md](certificate.md)) |
| `vpn-bot-wizard-protocol` | Mode «📦 Установка протокола» (plan / apply / verify / rollback of `vpn-bot-protocol-install`, [protocol-install.md](protocol-install.md)) |
| `vpn-bot-wizard-site` | Mode «🌐 Сайт» (plan / apply / verify / rollback of `vpn-bot-site`, the decoy site, [site.md](site.md)) |
| `vpn-bot-wizard-ipchange` | Mode «🌐 Смена IP» (the host's part of an IP change — `.env`, the WARP anti-loop route — and the bot's part asked through `ask_bot`, [ip-change.md](ip-change.md)) |
| `vpn-bot-wizard-domain` | Mode «🌐 Смена домена» (the host's part of a domain change — the certificate through `vpn-bot-cert`, REALITY serverNames, nginx's `server_name`, `.env` — and the bot's part asked through `ask_bot`, [domain-change.md](domain-change.md)) |
| `vpn-bot-wizard-snapshot` | The full snapshot's library: THE registry of what a snapshot holds, its format, the layout ([backup-restore.md](backup-restore.md)) — loaded by the two helpers below like the lib |
| `vpn-bot-wizard-backup` | Mode «💾 Полный бэкап» (read-only: the full snapshot into the bot's RuntimeDirectory; the bot encrypts and sends it) |
| `vpn-bot-wizard-restore` | Mode «♻️ Восстановление» (a full backup laid over this host: plan / apply / verify / rollback to the host's own snapshot, [backup-restore.md](backup-restore.md)) |
| `vpn-bot-wizard-rollback` | Mode «↩️ Откатить версию» (the list of deploy backups, then deploy.sh's `ROLLBACK_ARCHIVE` — the mechanism of its own rollback, [version-rollback.md](version-rollback.md)) |
| `vpn-bot-wizard-reboot` | Mode «🔁 Безопасный ребут» (the gate — dkms for the kernel GRUB boots, nothing running —, a delayed reboot whose job checks it again, [reboot.md](reboot.md)) |
| `vpn-bot-wizard-postboot` | Mode `postboot`: the report after a boot (read-only; the self-check's checks, the egress, warp-failsafe, the restarts, [reboot.md](reboot.md#the-report-after-a-boot)) |
| `vpn-bot-wizard-reality` | Mode «🔑 Ротация REALITY» (a new X25519 key and/or shared shortId, the shortId with a grace; also the REALITY part of «Компрометация», loaded like the lib — [reality-rotation.md](reality-rotation.md)) |
| `vpn-bot-wizard-compromise` | Mode «🚨 Компрометация» (the ticked secrets in one run: the host's part — REALITY, the TOTP key file, a leftover claim file —, the bot's through `ask_bot`, [compromise.md](compromise.md)) |
| `vpn-bot-wizard-core` | Mode «⬆️ Xray / Hysteria2» (any GitHub release or a kept binary, or Xray's geodata, checked, tested with the live config before an atomic swap, verified, rolled back, [core-update.md](core-update.md)) |
| `vpn-bot-wizard-packages` | Mode «📦 Пакеты ОС» (the main server's OS packages, by their risk labels: a fresh check and the pre-checks in the plan, apt noninteractive with the changed conffiles kept, the services on old libraries restarted, the report; no rollback — apt has none; the engine is `/usr/local/sbin/vpn-pkg-update`, [packages.md](packages.md)) |
| `vpn-bot-wizard-settings` | Mode «⚙️ Параметры» (the chosen parameters of `.env` and nothing else of it: checked by the real `load_settings` before the disk, an atomic replacement, the services' environment files, the restart of what reads them, verify by the bot's polling, rollback, [parameters.md](parameters.md)) |
| `vpn-bot-wizard-drift` | Mode «🔧 Привести к репозиторию» (one difference that stopped an update: the files and the tools of the target commit, a backup, a check, the restart, the rollback; for SSH your own login within 10 minutes, [drift.md](drift.md)) |
| `vpn-bot-wizard-repair` | Mode «🔧 Починить» (one action of a fixed list for one item of the self-check's report, then that item's check: a failed unit, permissions, helpers, the firewall, WARP, disk space, the AmneziaWG module, [repair.md](repair.md)) |
| `vpn-bot-wizard-protoback` | Mode «↩️ Return of a protocol» (a protocol the bot removed from the server comes back from the backup of its removal: files, packages, accounts, services; if it does not come up, all of it goes again, [protocol-uninstall.md](protocol-uninstall.md#bringing-a-protocol-back)) |
| `vpn-bot-wizard-subscription` | Mode «🔗 All-in-One subscription» (the subscription endpoint on or off: its name, certificate, port, unit, firewall and a TLS handshake, [subscription.md](subscription.md#switching-it-on-and-off-from-the-bot)) |
| `vpn-bot-totp-reset` | The emergency TOTP reset (root CLI, never called by the bot); also takes the secret away from the [rescue bot](rescue-bot.md) |

In the helper-nonroot model the bot reaches the launcher through one sudoers line
(`deploy/sudoers.d/vpn-bot.example`):

```
/usr/local/sbin/vpn-bot-wizard launch *
```

Run through sudo, the launcher inherits the bot's mount namespace — `ProtectSystem=strict`
in `deploy/vpn-bot.nonroot.example.service` makes `/run`, `/var/lib` and `/var/log`
read-only there — so `launch` first re-executes itself in PID 1's mount namespace
(`nsenter --mount=/proc/1/ns/mnt`), the same escape as `vpn-bot-ufw-apply`.

The launcher re-checks everything against its own table (`MODES` in
`vpn-bot-wizard-lib`): an unknown mode, a run id that is not a positive integer, an
unknown parameter, a value outside its type (integer range, `0`/`1`, enumeration) is
refused with exit 2 **before** anything runs. The bot validates the same parameters
first (`services/wizard_modes.py`); a test keeps the two tables identical.

## A run

1. The bot inserts a row into `wizard_runs` with `active = 1`. A UNIQUE index on
   `active` is the **global lock**: a second run cannot start while one is active
   (two quick taps cannot both win).
2. It asks the launcher to start a phase. The launcher refuses while any
   `vpn-bot-wizard-*` unit is active or `/run/vpn-bot-wizard.lock` is held, writes
   the first status line, then starts the phase **only** through
   `systemd-run --unit=vpn-bot-wizard-<id> --collect`. The run therefore survives a
   restart of the bot — which the `update` mode itself causes.
3. Inside the unit, `vpn-bot-wizard run` holds `/run/vpn-bot-wizard.lock` and drives
   the mode helper through its contract:

   | Phase | Steps | Outcome |
   |---|---|---|
   | `plan` | `<helper> plan` — a dry run that prints what would change | `planned` (waits for «✅ Применить» / «✖️ Отменить», 30 min) or `failed` |
   | `execute` | `<helper> apply`, then `<helper> verify`; on any failure `<helper> rollback` | `succeeded`, `rolled_back` or `failed` |

   A run started *confirmed* does not wait after its plan, unless the plan's event says `ask`: it
   does more than the screen before the start named.

   A read-only mode skips the confirmation and goes straight to `execute`; its
   `rollback` only removes its own artifact and the run stays `failed`.
4. Progress is JSON lines in `/var/lib/vpn-bot-wizard/<id>.status` (root:vpn-bot, 0640). The
   bot reads it every 3 s, edits **one** message ([its view](#progress-one-view)), and turns it into
   the plan or the final report. The last line is always `{"event": "finished"}`; a
   unit that ended without it (killed) makes the run `failed`.
5. Every step's output goes, redacted, to `/var/log/vpn-bot-wizard/<id>.log`
   (root:vpn-bot 0640). «📄 Лог» sends it as a file (redacted again on the way out).

States in `wizard_runs.state`: `planned`, `running`, `verifying`, `succeeded`,
`rolled_back`, `failed`, and `cancelled` (a plan that was declined or expired).

### Progress: one view

Whatever takes the bot longer than a second — a run of the wizard, a relay's update, the packages, a
broadcast, a DNS check — looks the same (`bot/progress.py`):

```text
📦 OS packages

✅ reading the package lists
🔄 installing the packages — 12/46
⚪ restarting the services

***
26%
```

* ✅ done, 🔄 runs (with its counter when there is one), ⚪ waits, ❌ failed, ⏭ skipped; the line under the
  running step is the last thing it said. The result closes the same list.
* The stars (one to six, over and over) move with time, every 3 s, also while a step says nothing; the
  percentage stands on the line below them when it is known. They never make the bot ask the helper or a relay more often.
* A frame never sends a message: on a 429 the bot waits as long as Telegram asked, without a network the
  frame is skipped. The animation is stopped, and its last frame waited for, **before** the result. After a
  restart of the bot the progress goes on in the same message.
* The steps are real: the engine's `steps` event, and for a mode without steps of its own plan → apply →
  verify with the helper's last line under the running one. A rollback is listed only once it has begun.
* A handler shows its work with `working()` (or `reading()`, when the screen waits for its data first); a
  service tells its stages through `on_stage` (`utils/stages.py`). Work under a second is not shown at all.
  What waits for a person or a date (a request, a pairing code, a grace period) keeps its ⏳.
* `tests/test_waiting_texts.py` refuses a new text of waiting outside this view.

### After a restart

At start the bot finds the active run, logs `Setup wizard: resuming run #N`, and
follows the status file and the unit to the end. The final report is sent exactly
once (`wizard_runs.reported_at`), also when the bot died between the end of the run
and the report. A report Telegram did not take is tried again every pass for 24 hours;
the mode's after-success / after-finish steps (a firewall apply, a restore's audit) run
once for it per bot process, not once per pass. The monitor never writes a traceback to `bot.log`: it runs in the
very window in which `deploy.sh` scans the log after the restart it caused.

### History

«📜 История» lists the runs with their state; each run has its card, its log and —
for the dump — its file. Every action is in the audit log (entity `wizard`):
`wizard_run_started`, `wizard_plan_ready`, `wizard_run_confirmed`,
`wizard_run_finished`, `wizard_log_sent`, `wizard_schedule_changed`.

## The modes

### 🩺 Самопроверка (read-only)

Changes nothing. Each check is a green / yellow / red item; under the report stand the buttons that repair the red and
yellow ones ([repair.md](repair.md)):

| Check | Red | Yellow |
|---|---|---|
| `root_dir` — `/` itself is `0755 root:root` | anything else: every service that does not run as root is down | — |
| `listeners` — `vpn-bot-ufw-apply listeners` | a public TCP listener the firewall set neither allows nor declares closed | no verdict / helper missing |
| `module` — only while AmneziaWG is used: its kernel module | not loaded | none for the newest kernel installed: a reboot into it would leave awg0 and WARP down |
| `warp` — only when WARP is deployed (`WARP_CONFIG_PATH`, default `/etc/amnezia/out-warp.conf`, or `warp-routes` enabled); see [below](#the-warp-items-intent-against-fact) | WARP turned on but `out-warp` has no fwmark table; full tunnel without its default route | the split routes in table T do not match the intent |
| `warp:rule` — only while AWG is installed | no `ip rule from <AWG_NETWORK> lookup T` (selective / full tunnel) | the same with split off (harmless until it is turned on) |
| `warp:clients_nat` — only while AWG is installed and split is not off | no MASQUERADE/SNAT on `out-warp` for the client subnet: AWG clients leave into WARP without SNAT | nat table unreadable |
| `warp:egress` — per address xray (`sendThrough`) / danted (`external:`) send from | the address is not on an up `out-warp`; the probe leaves the wrong way; no SNAT for it on the WAN, or on `out-warp` for an address that is not the tunnel address | split off but it still leaves via `out-warp`; `WARP_PROXY_EGRESS` on and nobody bound to the tunnel address; the addresses, the WAN or the nat table unreadable |
| `failed_units` — `systemctl --failed` | any failed unit | — |
| `certs` — `vpn-bot-cert status --json` ([certificate.md](certificate.md#the-self-check)): the bot's acme.sh domain, every installed reader of the registry; one item `cert:<key>` per problem the helper reports. Without the helper (a host not deployed yet): every acme.sh certificate, `/etc/hysteria/cert.pem`, `SUBSCRIPTION_TLS_CERT` | < 7 days left (also on a reader's stale copy); reloadcmd neither `vpn-bot-cert deploy` nor the old hook; no acme.sh `--cron`; another domain copies over the registry's files | < 21 days left (acme.sh renews at 30); the old hook as reloadcmd (adopt it); a reader's copy differs from acme.sh's, or wrong owner/mode; acme.sh renews with another token |
| `helpers` — `OUT_OF_REPO_HELPERS` of this role vs the checkout | a `required` helper missing | an installed copy differs (the next deploy closes it) |
| `perms` — `DB_PATH` (0600) and its directory (0700), owner `vpn-bot` when it exists; `.env` root-owned, not world-accessible, not group-writable | any deviation | — |
| `disk` — `/`, `/var`, the checkout | < 1 GiB or < 5 % free | < 15 % free |
| `reboot` — `/var/run/reboot-required` | — | a reboot is required (with the packages) |
| `legacy_env` — the obsolete `RELAY_ENABLED` / `RELAY_NAME` / `RELAY_HOST` / `RELAY_SOURCE_IPS` in `.env` | — | they are still there: the bot does not read them (relays live in the database) — delete them ([relay.md](relay.md#the-obsolete-relay_-in-env)) |
| `netplan` — how the WAN interface (the default route's device) gets its IPv4 in `/etc/netplan/*.yaml` | the static address in it is not the one that works now: a reboot brings the old one back — «🌐 Fix the address in netplan» ([ip-change.md](ip-change.md#a-static-netplan)) | a static `addresses:` with the current address: when the hoster moves the server, the host keeps it and loses the network; dhcp4, no netplan, or the WAN not in it — green |
| `core` — per installed core (xray, hysteria): `<binary> version` against the version the bot pinned (`schema_meta` `core_versions`, `mode=ro`) and the latest GitHub release (cached 12 h in `core-releases.json`) | — | an update is available, or the binary is not the pinned one ([core-update.md](core-update.md)); GitHub unreachable is green with the reason |

Each item is shown in the reader's language: the helper writes `msg` and `args` next
to the English `text`, and the bot renders the i18n message `svc_<msg>` with them
(`i18n/service_ru.py`, `services/service_text.py`). `text` stays the log line. An item
without a code is recognised by its text; one the bot does not know at all is shown as a
general phrase, with the helper's English in the collapsed «Технические подробности» at
the end of the message. The English templates live in the helper (`MESSAGES`) and equal
`i18n/service_en.py`; a test keeps the two in step.

Every other line of the wizard goes the same way: plans, progress, failed steps, results and
the reasons in `reboot.json`. A helper builds a phrase with `phrase("<code>", "English {x}", x=…)`
from `vpn-bot-wizard-lib`, and the event carries `msg`/`args` next to `text` (`why` →
`why_msg`/`why_args`). A plan is said line by line: a diff, a command or a config line stays as it
is. The title of a finding is the name of its check (`say_check_<key>` in `i18n/service_ru.py`).
The block `deploy.sh` prints (`===== DEPLOY OK =====`, the rollback's plan and report) becomes one
sentence, the block itself goes into the details.

#### The `warp` items: intent against fact

The check looks for a **discrepancy between what the bot was told and what the kernel
routes**; it never demands one particular mode. Every source of intent is the one the
bot itself uses, read-only:

| Intent | Source |
|---|---|
| WARP on / off | `warp_settings.enabled` in `vpn.db` (`sqlite3` `mode=ro` — the bot owns the WAL; never written) |
| split off — **all direct** | the marker `WARP_SPLIT_DISABLED_MARKER_PATH` (default `/etc/vpn-bot/warp-split.disabled`), written by `vpn-bot-warp-split-state off` |
| split on — **selective** | no marker, a non-empty `WARP_SPLIT_LIST_PATH` (default `/etc/vpn-bot/warp-split.list`; IPv4, comments and `0.0.0.0/0` dropped, each network once) |
| **full tunnel** | no marker and no (or an empty) list: `vpn-bot-warp-split apply` then refuses to blackhole and leaves awg-quick's `default dev out-warp` in table T. The state of `vpn-bot-warp-split.service` is not intent: with a non-empty list the bot's own panel wants the list too (`n_table == n_list`), so a disabled unit that left the default behind is the same 🟡 the panel shows |
| AWG clients exist | no `/etc/vpn-bot/uninstalled/awg` (the marker `vpn-bot-protocol-uninstall` writes) |
| proxies egress through WARP | the live xray `config.json` (`XRAY_CONFIG_PATH`; `sendThrough` of every outbound) and `external:` in `/etc/danted.conf`; `WARP_PROXY_EGRESS(_ENABLED)` is what makes the bot emit `sendThrough` = the `[Interface] Address` of the WARP config |

The facts: `awg show <iface> fwmark` (table T), `ip -4 route show table T`, the
`n_table` of `vpn-bot-warp-split-state status` (its own count of `<prefix> dev
out-warp`), `ip -4 rule show`, `ip -4 -br addr show`, `ip -4 route show default` (the
WAN device — never assumed to be `eth0`), `ip -4 route get <probe> from <A>` (a FIB
lookup through the policy rules; no packet is sent; the probe is a TEST-NET address
outside the split list, `1.1.1.1` last) and `iptables -t nat -S POSTROUTING`. Nothing
else runs: no `-A`/`-D`, no `ip route add`.

`warp`:

| State | Verdict |
|---|---|
| WARP not deployed | 🟢 nothing to check |
| `warp_settings.enabled = 0` | 🟢 turned off by the administrator (noted when `out-warp` is up all the same — systemd keeps it in observer mode) |
| turned on (or `warp_settings` unreadable) and `out-warp` has no fwmark | 🔴 |
| split off | 🟢 when table T has **no** route via `out-warp` (the anti-loop route via the WAN stays); any route via `out-warp` → 🟡, a default via `out-warp` → 🟡 «off turned into a full tunnel» (the PR #274 class) |
| selective | 🟢 when the `dev out-warp` prefixes in T equal the list; another count → 🟡; a default via `out-warp` → 🟡 (full tunnel instead of selective) |
| full tunnel | 🟢 with a default via `out-warp`, 🔴 without |

`warp:rule` exists only while AWG is installed — without AWG there is no client subnet
and no rule to want. `warp:clients_nat` likewise, and only when split is not off (with
split off no client enters WARP): the client subnet's source is not WARP's address, so
entering the tunnel it needs a MASQUERADE/SNAT on `out-warp` (`-o out-warp -j
MASQUERADE`, installed by `warp-routes`); without one → 🔴 «AWG clients leave into WARP
without SNAT». Without AWG clients the item is not shown at all: whether the host still
matches the warp-routes recipe is the business of the host invariants / drift checks,
not of the egress self-check.

`warp:egress` — for every address A a proxy sends from, unless A sits on another
interface (a second public IP is not WARP's business). It runs whatever
`warp_settings` says: a proxy bound to the tunnel address uses `out-warp` either way.

| Check | Verdict |
|---|---|
| A is not on `out-warp`, or `out-warp` is down | 🔴 in **every** split mode: xray/danted cannot send a single packet |
| split off | the probe from A leaves via the WAN **and** a MASQUERADE/SNAT covers A there (`-s A/32 -o <wan>`, or a broader plain rule) → 🟢; no such rule → 🔴 (VLESS/SOCKS5 leave with A and no SNAT; hy2 may still work); still via `out-warp` → 🟡 |
| selective | a probe in the first listed prefix via `out-warp`, a probe outside the list as when split is off; any difference → 🔴 |
| full tunnel | the probe via `out-warp`, else 🔴 |
| through `out-warp` (selective / full tunnel) | A is the tunnel address (the `[Interface] Address` of the WARP config; unreadable → the address on `out-warp`): **no NAT required** — the source is the one WARP accepts, and `vpn-bot-warp-routes` installs none for source-bind proxies; the route and A on the interface are enough. Another address on `out-warp` needs `-o out-warp` MASQUERADE/SNAT, else 🔴 (WARP drops it) |
| `WARP_PROXY_EGRESS` on, nobody bound to the tunnel address | 🟡 (the proxies egress from the host IP) |

**Daily run.** «⏰ Ежедневная самопроверка» (stored in `schema_meta`,
`wizard_selfcheck_daily`) starts a self-check every 24 hours when nothing else runs.
It sends a message to every superadmin **only when** an item is yellow or red, or the
run itself failed; an all-green day is silent.

### 📦 Диагностический дамп (read-only)

Collects, into `/var/lib/vpn-bot-wizard/<id>.dump.txt` (root:vpn-bot 0640): versions
(OS, kernel, python3, xray, hysteria, systemd), the checkout (`HEAD` by 12 hex digits, last commit,
dirty or not), the live `schema_version` against the checkout's
`CURRENT_SCHEMA_VERSION`, the units, `systemctl --failed`, the listeners (`ss`),
`ip rule` / `ip -6 rule`, and the tail of `bot.log` and of Xray's `error.log`
(parameter `lines`, 20–1000, default 200).

A log tail is judged by the **timestamp of its last ERROR line** («last ERROR at …
(3 h ago)»), never by how many there are. `bot.log` stamps carry their UTC offset
(local time, `%z`) and are read with it; Xray's have none and are the host's local time;
both are shown in UTC.

Everything goes through the redaction patterns of `utils/redact.py` (bot tokens, keys,
passwords, `secret=`, URL credentials, long hex). `verify` re-scans the file and refuses
one that still matches a pattern; the bot redacts again before sending. The dump asks
for the TOTP code (it carries the host's topology off the box).

### ⬆️ Обновить бота

The main server and every relay in one run — «⬆️ Обновить все серверы»: [fleet-update.md](fleet-update.md).

**One message, one confirmation.** The button edits THIS message: the deploy's steps ⚪ and
«✅ Подтвердить» / «✖️ Отменить» — no run exists yet. With TOTP the code prompt is in the same message
and the code is the confirmation (no «▶️ Продолжить», no second confirmation after the plan). The run
then starts *confirmed* (`WizardService.start(confirmed=True)`, `schema_meta` `wizard_confirmed_run`):
its plan — `CHECK=1` below — goes on to apply by itself, also across a restart of the bot. While it
runs the message carries only «📄 Лог», and the [steps](#progress-one-view) say what goes on; the line
«Состояние:» comes with the result — «✅ готово» / «❌ ошибка» with «📄 Лог» and «⬅️ Назад». A second press while a run is active answers «уже идёт, запуск #N» and
changes nothing. The plan's steps stay ✅ while apply's deploy (its tests skipped by the Phase 1
stamp) gets to them again — no step goes back to ⚪.

A thin wrapper around the one supported redeploy path, `scripts/redeploy.sh`:

* **plan** — `git fetch origin main`; the commits `HEAD..origin/main`, the
  `CURRENT_SCHEMA_VERSION` of both and the live schema; then `CHECK=1 redeploy.sh`
  (deploy.sh `PHASE1_ONLY=1`: the whole read-only Phase 1 — [CI's verdict](deployment.md#cis-verdict-instead-of-the-suite)
  or the test suite, the migration of a copy of the database, the other gates).
  `HEAD` already **is** `origin/main` (full SHAs — deploy.sh's own test): nothing to do,
  the run ends there. A checkout *ahead* of `origin/main` (a local commit) is not a no-op:
  the plan warns that the deploy resets the checkout and those commits are gone.
  The plan records the exact `origin/main` revision it describes.
* **apply** (the run's one confirmation was given before it started) — only that revision: `git fetch origin main` again, and
  if `origin/main` moved since the plan (other commits, maybe another migration than the
  one confirmed) nothing is deployed and the run fails with "start the update again".
  Then `redeploy.sh`. `deploy.sh` stops and restarts the bot; the run keeps going in its
  own unit. A push in the seconds between this check and redeploy.sh's own fetch is
  reported by verify («deployed X, the plan was for Y»), never hidden.
* **verify** — `===== DEPLOY OK =====` in the output and `vpn-bot.service` active.
* **rollback** — `deploy.sh` rolls itself back (code, venv, DB, configs, unit) and
  prints `===== ROLLBACK REPORT =====`; the step reports it and checks that the bot
  runs (`rolled_back`). No report — deploy.sh stopped before Phase 2 (nothing changed)
  or never finished — is `failed`: read the log.

**Progress.** The plan lists the deploy's steps ⚪ (preflight, fetch, tests, checks, backup,
install, restart, verify) above «✅ Подтвердить». While `CHECK=1` and the deploy run, the helper reads
redeploy.sh's output as it comes and writes a `deploy` event into the status file every 2 s
(`deploy_progress` of the [step markers](deployment.md#step-and-result-markers): each step's state
and the tests — done of `[deploy:tests total=N]`); the bot's message shows ⚪ 🔄 ✅ ❌ ⏭, «N/M» and
the percentage, edited at most every 3 s. The deploy restarts the bot: the message id is in
`wizard_runs`, the new process reads the same status file — fed from the deploy's output — and
edits the same message on, then closes it with the result (✅, or ❌ with the cause below).

A failure — of the plan's `CHECK=1` or of the deploy — shows **its cause**, not just «failed»:
the reason deploy.sh reported in its [result line](deployment.md#step-and-result-markers)
(another deploy runs, `git fetch`, CI still running or red, no ensurepip / test venv, the tests, a Phase 1 gate, a
Phase 2 step that was rolled back, …) in plain words, the step it stopped in, the lines of the
deploy log that tell it and the log's path on the server (`/root/deploy-<ts>.log`). The
helper's events carry `reason`, `fail_step`, `excerpt` and `deploy_log`; the classifier is the
DEPLOY VERDICT block it shares with the relay agent. A deploy that succeeded with a finding
(`[deploy:warn …]`) shows it under the report — among them `flaky_tests`: Phase 1's tests that
failed and passed when only they were run again ([deployment.md](deployment.md#flaky-tests-in-phase-1)).

The wizard calls `redeploy.sh` with `REDEPLOY_ATTACH=pipe`: `systemd-run --wait --pipe`
instead of `--pty` (there is no terminal) under `set -o pipefail`, so the wrapper waits
and exits with deploy.sh's code. The verdict is still read from the report text, as an
operator reads it. Parameter `force` (`0`/`1`) is `FORCE=1`. Parameter `accept` (`code:hash`, comma-separated) is
the differences the owner chose to leave: the deploy gets their `ALLOW_*` knobs and `DRIFT_ACCEPTED`, which keeps
the knobs from opening anything else.

**The check would stop a deploy.** A `CHECK=1` with findings fails the plan (`reason=checks`, or `ci_pending`,
`ci_failed`, `db_migration` when CI or the migration of a copy of the database stopped it first; `stops` with every item, the artifact `differences.txt`), apply is never reached. The message turns into «⚠️ Что разошлось» with its
buttons: [drift.md](drift.md).

**No total limit.** plan and apply have none (`MODES["update"]`: `None`): without a
verdict of CI the suite runs over 40 minutes on a 1 vCPU host, more as it grows. The helper stops waiting for `redeploy.sh`
only when it prints nothing for `DEPLOY_QUIET_LIMIT` (30 minutes) — the failure's reason is then
`stalled` («деплой слишком долго ничего не выводил — похоже, завис»), with the step and the last
lines, and the deploy itself is left running ([deployment.md](deployment.md#the-memory-limit-of-the-phase-1-tests)).

### 🔐 Сертификат и DNS

The mode `cert` (helper `vpn-bot-wizard-cert`, parameters `action` = `issue` | `renew` | `adopt`
| `deploy`, `names` — a comma list of DNS names, `zone` — the Cloudflare zone's **name**, or several,
comma-separated — the parameter kind `zones` — when the names span zones of the bot's token). It has no
button of its own in the menu: «🔐 Сертификат и DNS» opens the certificate's screen, which works out
the parameters (the names the certificate has, the zones of those names as the bot's token sees them) and
starts the run from there. A plan with the diff first (the acme.sh conf lines, the certificate before
and after, every reader of the registry and what happens to it), then «✅ Применить»; dangerous: TOTP
before the plan and before apply. apply takes a backup of everything it may touch (the acme.sh domain
directory, every reader's files, vpn-bot-cert's state) and runs the root helper; verify reads
`vpn-bot-cert status`; rollback restores the backup and acts on every reader again. No step changes
the host's network, so no dead-man is armed. Everything about it:
[certificate.md](certificate.md).

The zone travels as its name, not its id: 32 hex characters look like a secret to every redaction
(`utils/redact.py`, the run's stored parameters, the log) — vpn-bot-cert asks Cloudflare for the id
with the token itself.

### 📦 Установка протокола

The mode `protocol` (helper `vpn-bot-wizard-protocol`, parameters `proto` — the protocol, `domain` — one
DNS name the bot's certificate covers, empty = the certificate's own). No button of its own in the menu:
«⚙️ Модули протоколов» offers **📦 Установить** for a protocol that is not on the server and starts the
run from there. The plan is the root helper's (`vpn-bot-protocol-install plan`): every package, file, unit
and `.env` line, what is kept and why, what blocks; the steps of apply are shown with
`bot/progress.py`'s icons from the helper's `steps` events. Dangerous: TOTP before the plan and before
apply. Verify green → the install is committed and the bot restarted (it reads `XRAY_*` at start; the new
process reports the run); after the run's success the bot converges the firewall (`vpn-bot-ufw-apply
apply`) and says so in the report. No step changes the host's network, so no dead-man. Everything about
it: [protocol-install.md](protocol-install.md).

A status file may carry `{"event": "steps", "steps": {"<step>": "wait|run|ok|fail|skip", ...}}` — a mode
helper's own steps; the bot renders the last one (`install_step_<step>` labels).

### 🌐 Сайт

The mode `site` (helper `vpn-bot-wizard-site`, parameters `action` = `deploy` | `revert` | `resume` (end the pause of the site's events) and
`digest`, the first 16 hex of the uploaded archive's sha256; new parameter kind `digest` in both
mode tables). No button of its own in the menu: «🌐 Сайт» opens the decoy site's screen, which
receives the archive (a document, staged in the bot's RuntimeDirectory) and starts the run from
there. The plan is the root helper's (`vpn-bot-site plan`): the archive unpacked and checked in
isolation, the diff of files and pages, the spiderX pool before → after, the kept versions; apply
puts the new tree next to the docroot and swaps the two directories in one `renameat2` exchange;
verify GETs every page over HTTP/2 through nginx (ALPN h2, the domain's certificate), then commits
(the replaced tree kept, the last five). Dangerous: TOTP before the plan and before apply. After
the run's success the bot re-lays the keys whose stored spiderX left the pool. No step changes the
host's network (nor nginx's configuration, nor the certificate), so no dead-man. Everything about
it: [site.md](site.md).

### 🌐 Смена IP

The mode `ipchange` (helper `vpn-bot-wizard-ipchange`, parameters `old` and `new` — new parameter kind
`ipv4` in both mode tables). No button of its own in the menu: «🌐 Смена IP» opens the address's screen
(the address the bot expects, what the WAN and the egress say, whether the links carry an address or a
name) and starts the run from there — or the drift detector's alert does. The plan lists everything that
names the old address — `.env`, the WARP anti-loop route (the root helper), the bot's A records, the
failover set, the `failover_main_ipv4` override (the bot, through `ask_bot`), and what neither can change
(UFW rules, host files, a relay without an agent: shown). Dangerous: TOTP before the plan and before apply.
apply arms a dead-man first, verify checks from outside through a relay's agent, rollback puts back the
host's part and the bot its own. «🔗 Ссылки на DNS-имя» on the same screen is its own confirmed step.
Everything about it: [ip-change.md](ip-change.md).

### 🌐 Смена домена

The mode `domain` (helper `vpn-bot-wizard-domain`, parameters `stage` = `add` | `finish`, `old` and `new`
— new parameter kind `name`, ONE DNS name, in both mode tables —, `zone` — the new domain's — and
`old_zone` — the old domain's when it is another zone of the bot's token, else ""). No button of its own in
the menu: «🌐 Смена домена» opens the domain's screen, which works out the old domain (the certificate's
name) and the zones, and starts the runs from there. Two runs: **add** — the grace: the certificate covers the old
and the new names, REALITY's serverNames and nginx's `server_name` carry both, `.env`'s `XRAY_SNI` /
`HYSTERIA2_SNI` (and so the subscription's host) say the new one, the bot's A records, failover set and
relays follow; **finish** — after its own confirmation with the migration counter, only the old names go.
Dangerous: TOTP before the plan and before apply. apply takes the certificate first (it changes no network),
then arms a dead-man; verify checks a TLS handshake with each name on `127.0.0.1:8443` and from outside
through a relay's agent (`check-sni`). Everything about it: [domain-change.md](domain-change.md).

A `steps` event may carry `order` (the list of its steps): the status file's JSON has its keys sorted, so
the bot shows the steps in that order when it is there (every helper that sends `steps` sends it: `domain`,
`ipchange`, `protocol`, `site`).

### 💾 Полный бэкап / ♻️ Восстановление

The modes `backup` (helper `vpn-bot-wizard-backup`, read-only, no parameter) and `restore` (helper
`vpn-bot-wizard-restore`, parameter `digest` — the staged backup's sha256, first 16 hex). No button of
their own: «💾 Бэкап и восстановление» opens their screen. `backup` takes the full snapshot of the host
(the registry of `vpn-bot-wizard-snapshot`) into the bot's RuntimeDirectory; the bot encrypts it with the
offsite key and sends it — to the chat that asked, or every `OFFSITE_BACKUP_INTERVAL` to every superadmin
(a scheduler of the wizard's idle loop). `restore` lays a backup the bot decrypted, checked and staged
over this host — a fresh install after its claim or a working one: the plan (what is overwritten, the
protocols installed, the schema), then apply with a dead-man (the bot is stopped: a detached run), verify
with the self-check, a rollback to the host's own snapshot taken first. After a restore that moved the
address, «🌐 Смена IP» starts by itself and the relays are re-pointed. Dangerous: TOTP before the download,
before the upload and before «✅ Применить». Everything about it: [backup-restore.md](backup-restore.md).

### ↩️ Откатить версию

The mode `rollback` (helper `vpn-bot-wizard-rollback`, parameter `archive` — a deploy backup's name
without `.tar.gz`, new parameter kind `backup` in both mode tables: `backup-<7–16 hex>-<YYYYmmddTHHMMSS>`,
or "" for the list). Its menu button starts a run with no archive: the plan is the LIST of deploy backups
(an event `backups`: each one's time, version, commit subject, schemas, whether it can be taken and whether
the database is kept or goes back) and the run ends there; a button per backup that can be taken starts
the run of that one — its plan is deploy.sh's `ROLLBACK PLAN` and, when the database goes back, the data
loss with the backup's exact time. apply runs `ROLLBACK_ARCHIVE=<backup> redeploy.sh`, streaming the
deploy's steps like «Обновить бота»; verify wants `===== ROLLBACK OK =====`, the planned revision and the
bot running; a `ROLLBACK REPORT` is `rolled_back`. Dangerous: TOTP (`wizard_rollback`) for the list, the
backup picked and «✅ Применить». Everything about it: [version-rollback.md](version-rollback.md).

### 🔁 Безопасный ребут

The mode `reboot` (helper `vpn-bot-wizard-reboot`, parameter `delay`, 30–600 s, default 60). The plan is
the gate (red blocks): `dkms status` must say amneziawg is installed for the kernel GRUB boots next, no other
wizard run, deploy or relay update, no dpkg; `/var/run/reboot-required` only informs. apply arms a transient
timer `vpn-bot-wizard-<id>-reboot` whose job (`fire`) checks the gate once more under the wizard's lock, then
`systemctl reboot`; verify: the timer waits. While it waits no run starts. Dangerous: TOTP (`wizard_reboot`).

After the boot the bot starts the read-only mode `postboot` (no button) once per boot id: listeners, WARP's
table and rules against the intent and the proxies' egress (the self-check's own checks), the host's own
egress, failed units, what warp-failsafe logged, the restarts since the boot. After a safe reboot the
report goes to every superadmin always; after any other boot (the scheduled `even-day-reboot.timer`, …) on
a deviation only, or always — «📨 Отчёт после загрузки» in the menu (`schema_meta` `wizard_postboot_report`).
Everything about it: [reboot.md](reboot.md).

### 🔑 Ротация REALITY

The mode `reality` (helper `vpn-bot-wizard-reality`, parameters `stage` = `rotate` | `finish`, `key`, `sid`,
`grace` (`0`/`1`) and `old_sid` — new parameter kind `sid`, a REALITY shortId, 2–16 lowercase hex of even
length, in both mode tables). No button of its own in the menu: «🔑 Ротация REALITY» opens its screen (the
public key, the shared shortId, the grace, the links imported by hand) and starts the runs from there. A
private key is ONE per inbound — a new key has no grace and breaks every link imported by hand at once (the
plan says so, with the count); a shortId is a list — the new one is added next to the old one until «🏁
Завершить переходный период». The keys' stored shortId (`payload.short_id`, which the links and the subscriptions render)
moves through `ask_bot`. verify: `xray run -test` before the swap, the listener, `s_client`, a handshake of
xray as a client on loopback with the new key and shortId. Dangerous: TOTP before the plan and before apply.
apply arms a dead-man. Everything about it: [reality-rotation.md](reality-rotation.md).

### 🚨 Компрометация

The mode `compromise` (helper `vpn-bot-wizard-compromise`, parameters `hy2`, `socks5`, `subs`, `reality`,
`totp` — `0`/`1`). No button of its own: «🚨 Компрометация» opens the checkboxes with «затронет N
пользователей» and starts the run. REALITY without a grace (the REALITY helper's code) and the TOTP key file
on the host; the Hysteria2 / SOCKS5 passwords, the subscription tokens and the TOTP re-encryption by the bot
(`ask_bot`). The bot's rotations are never rolled back (an undo would bring the leaked secrets back); ONE
broadcast after the run. Dangerous: TOTP before the plan, before apply and before the broadcast. Everything
about it: [compromise.md](compromise.md).

### ⬆️ Xray / Hysteria2

The mode `core` (helper `vpn-bot-wizard-core`): parameter `component` = `xray` | `hysteria2` | `geodata`, and
`version` (a tag; empty = the latest stable release). No button of its own: «⬆️ Xray / Hysteria2» opens the screen
of the cores, and from there each core's versions:
- the latest stable release and the latest prerelease, both found in GitHub's LIST;
- any version, a downgrade included;
- a binary the host KEPT (no download).

The run:
- **plan**: refuses a version that is too old for a feature the live config uses, and a unit that would not
  give the new binary `CAP_NET_BIND_SERVICE`. It downloads the release and checks its sha256 (the release's
  `.dgst` / `hashes.txt` and GitHub's digest) and gives the changelog link.
- **apply**: tests the new binary with the live config BEFORE the swap, keeps the replaced one, swaps it
  atomically and restarts.
- **verify**: checks the version, the binary the unit runs, the listener, Xray's API, `s_client`, the journal
  since the restart and a test client's handshake.
- **rollback**: puts the previous files back.

Xray's geodata is a separate run (`component=geodata`). The bot pins the version (`schema_meta`
`core_versions`), and the self-check reports an update in yellow. Dangerous: TOTP. Everything about it:
[core-update.md](core-update.md).

### 📦 Пакеты ОС

The mode `packages` (helper `vpn-bot-wizard-packages`, the engine `vpn-pkg-update` loaded as a module): parameter
`scope` = `all` | `nored` (all but 🔴) | `green` | `security` | `security-nored` | `security-green` (the last two: the bot's automatic runs), `risk` (the admin's own labels). With `owner` = `ubuntu` | `bot` and `choice` (when it was chosen) the run installs nothing: it changes [who installs the security updates](packages.md#who-installs-the-security-updates) of the main server. No button in the plan list: «📦 Пакеты ОС» opens the packages screen of every host
(main and the relays), whose main-server buttons start this mode.

- **plan**: a fresh check — `apt-get update` (a broken source is a yellow line, never a failure), the simulated
  upgrade, what the scope installs with [labels](packages.md#the-labels), what is left out and why, held and kept-back packages, unattended-upgrades, a reboot already required —
  and the pre-checks: the dpkg lock, `dpkg --audit`, free space (a red one blocks the plan). Nothing in the scope: a
  plan with nothing to confirm.
- **apply**: the upgrade in this run's unit (needrestart may restart the bot; the unit goes on), noninteractive,
  `--force-confold`; then the services needrestart lists, `vpn-bot.service` last.
- **verify**: the report — the packages set up, the conffiles that kept the host's version (yellow), the restarts
  (a failed one: red), a unit failed since the run (red), `is-system-running`, a reboot required and why, the reboot
  BLOCKED when amneziawg is not built for the new kernel. A successful run with a reboot required ends with
  «🔁 Безопасный ребут».
- **rollback**: none — apt has no undo; says so, and the run ends failed.

Dangerous: TOTP (`wizard_packages`) before the plan and before apply. The mode (manual / auto security
in a window), the level of the notifications and the relays: [packages.md](packages.md).

### ⚙️ Параметры

The mode `settings` (helper `vpn-bot-wizard-settings`): parameters `changes` (`KEY:value;KEY:-`, a text as its code
points; the keys, kinds and limits are the table `SETTINGS` of `vpn-bot-wizard-lib`) and `base` (the start of the sha256
of the `.env` the bot showed). No button in the wizard's menu: «🛡 Админ-панель → ⚙️ Параметры» starts it, and
«⚙️ Модули протоколов» for a protocol its `*_ENABLED` flag switches off. Dangerous: TOTP (`wizard_settings`). The steps
and the screens: [parameters.md](parameters.md).

### 🔧 Привести к репозиторию

The mode `drift` (helper `vpn-bot-wizard-drift`): parameters `code` (the kind of the difference, of `DRIFT_CODES`),
`path` (the file) and `origin` (the update run whose screen it came from; `0` — the alert about the host state). No
button in the wizard's menu: «⚠️ Что разошлось» and the alert start it. What may be touched the helper works out itself
from the target commit; the parameters only pick from that list. Dangerous: TOTP (`wizard_drift`). The actions and
the checks: [drift.md](drift.md).

### 🔧 Починить

The mode `repair` (helper `vpn-bot-wizard-repair`): parameters `action` (of `REPAIR_ACTIONS`), `unit` (the failed unit it
is about) and `origin` (the run whose report the button stood under). No button in the wizard's menu: the reports of the
self-check and of a boot start it. Dangerous: TOTP (`wizard_repair`). The actions and what is never started:
[repair.md](repair.md).

### 🔗 All-in-One subscription

The mode `subscription` (helper `vpn-bot-wizard-subscription`): the parameter `action` = `on` | `off`. No button in the
wizard's menu: «🔗 All-in-One» in «🧩 Протоколы и маршрутизация» starts it. The helper loads `vpn-bot-wizard-settings` for
what every change of `.env` does: the check by `load_settings`, the restarts, the wait for the bot. Dangerous: TOTP
(`wizard_subscription`). What is checked and what is put back:
[subscription.md](subscription.md#switching-it-on-and-off-from-the-bot).

### 🛰 Relay

Not a mode: the wizard's «🛰 Relay» opens the admin panel's ONE relay screen — see
[relay.md → Managing relays in the admin panel](relay.md#managing-relays-in-the-admin-panel).

### 🔑 SSH-порт relay

Not a mode either: every relay with an agent, its SSH port and its move to `SSH_PORT`. Per relay
«✅ Подтвердить закрытие …» / «Оставить …» (phase 1), «↩️ Вернуться к переезду» (held) and
«✏️ Сменить порт» (phase 1 to a new port at once, no deploy). All behind TOTP — see
[host-state.md → A relay's migration from the bot](host-state.md#a-relays-migration-from-the-bot).
A relay still on 22 or without its input filter (what the installer leaves a new relay with) shows
a warning and **«🛡 Довести до нормы»** there.

### 🛡 Входной фильтр relay

Not a mode: every relay with an agent and its input filter (`vpn-relay-apply input-status`), and
**«🛡 Довести: <relay>»** for each one not at the defaults (SSH on 22, the filter off) — the way back
after «Позже» under the bot's alert. «Довести» turns the filter on (confirmed by a new ssh session of
the bot), then moves SSH off 22, each step rolled back when it fails; TOTP (`relay_harden`) — see
[relay.md → Bringing a relay to the defaults](relay.md#bringing-a-relay-to-the-defaults).

## The helpers' library

`vpn-bot-wizard-lib` is what the modes build on (the full backup and the restore add their own library,
`vpn-bot-wizard-snapshot`, on top of it):

* **dead-man** — `deadman_arm(run, seconds, helper, params)` arms
  `systemd-run --unit=vpn-bot-wizard-<id>-deadman --on-active=<N> --collect <helper>
  rollback --run <id> --deadman`; `deadman_disarm` stops the timer before it fires (a rollback
  it has already started runs to its end). A step that touches
  the network arms it first, so a lost SSH session cannot be the end of the story.
  «🌐 Смена IP» arms it before any change of the host; `update` relies on deploy.sh's own
  rollback.
* **a step the bot does** — `ask_bot(ctx, what, timeout=…)` writes `{"event": "ask", "what",
  "nonce"}` and waits for the bot's answer in `/run/vpn-bot/wizard/<id>.<nonce>.json` (the bot's
  RuntimeDirectory; read with `O_NOFOLLOW`, a regular file of the bot's user, 64 KiB at most, the run
  and the nonce must match, removed once read). The bot's monitor sees the `ask` in the status file it
  follows anyway (`StatusSnapshot.pending_ask`) and a mode's tick hook answers it — «🌐 Смена IP» asks
  the bot to plan, write and check its DNS records. The answer is data, never a command.
* **backup before a change** — `backup_paths(run, paths)` writes a tar.gz with a
  sha256 manifest to `/var/lib/vpn-bot-wizard/backups/<id>/` (0600) — never over another one of the
  same second (`backup-<ts>~NN.tar.gz`, which sorts after it: the newest is the last one sorted);
  `restore_backup(archive)` puts the files back with their modes and owners.
* **log** — `/var/log/vpn-bot-wizard/<id>.log`, every line redacted.
* **a probe next to the step** — `spawn(argv)` / `reap(proc)`: a process in its own session (xray or hysteria
  as a client on loopback), stopped with its group; argv only, like `run_cmd`.
* **GitHub releases** — `github_release(repo)` (`/releases/latest`: no drafts, no prereleases) and
  `fetch_url(url)` (https only, redirects to https only, size-capped); `core_pins(env)` reads the versions the bot pinned
  (`schema_meta` `core_versions`, `mode=ro`).

Test seam: `VPN_BOT_WIZARD_SELFTEST=1` re-roots every path under
`VPN_BOT_WIZARD_ROOT` and refuses any command that is not a stub in
`VPN_BOT_WIZARD_SELFTEST_BIN`; every URL `fetch_url` reads is a file of `VPN_BOT_WIZARD_SELFTEST_RELEASES`
(a missing one is "offline" — a test never reaches the network). Production never has these variables (sudo resets the
environment, systemd starts the unit with a clean one).

## TOTP

### Enabling

«🔐 Безопасность → 🔐 Включить TOTP», or the optional step the bot offers right after a
successful first-superadmin claim ([install.md](install.md)):

1. The bot shows the secret as a QR (`otpauth://totp/vpnbot:<user>?secret=…`, SHA1,
   6 digits, 30 s) and as base32 text with the same URI — for an app that cannot scan.
2. You send the current 6-digit code.
3. TOTP is on, and **10 one-time backup codes** are shown **once**.
4. «✅ Я сохранил коды» deletes the codes message. The secret and QR messages are
   deleted as soon as the code is accepted; every message carrying a code you typed is
   deleted as soon as the bot read it.

### Storage

* The secret is stored only Fernet-encrypted (`totp_credentials.secret_enc`). The key
  is `/etc/vpn-bot/totp.key` — created on the first enrollment, mode 0600, owned by the
  bot's user; the bot refuses a key file that is a symlink, not a regular file, or
  readable by anyone else. In the helper-nonroot model the bot cannot write
  `/etc/vpn-bot`; create the key once as root (a Fernet key is 32 random bytes,
  url-safe base64):

  ```bash
  python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())' | sudo install -o vpn-bot -g vpn-bot -m 0600 /dev/stdin /etc/vpn-bot/totp.key
  ```

* The key file may hold several keys, one per line (MultiFernet: the first encrypts, every one decrypts) —
  only while «🚨 Компрометация» re-encrypts the secrets ([compromise.md](compromise.md)).
* A key file that disappears while credentials exist is never replaced with a new one
  (that would hide the loss): the check fails closed and points at the reset below.
* Backup codes are stored only as `hashlib.scrypt` (N=2¹⁴, r=8, p=1, a 16-byte salt per
  code); a redeemed code has `used_at` and never matches again. «🔐 Безопасность» shows
  how many are left. «🔑 Перевыпустить резервные коды» needs a **TOTP** code (a backup
  code is not enough) and invalidates the old ones.
* The key (`/etc/vpn-bot/totp.key`) is in the full backup (entry `totp_key`), so it travels
  with the encrypted backups and a restore brings it back.

### Checking a code

* Window ±1 step (±30 s).
* Replay: the time-step of the last accepted code is stored (`last_used_step`); a code
  of that step or an older one is refused — also after a restart.
* 5 wrong codes in a row → input locked for 15 minutes and an alert to every
  superadmin. The counter and the lock are in the database: a restart does not lift
  them. A correct code resets the series.
* A command (`/cancel`, `/help`, `/admin`, …) typed while a code is asked is not a
  code: it leaves the code step (an unconfirmed secret and its QR are deleted) and
  runs as usual. It is not counted as a wrong code.

### Where it is asked

Only when the superadmin has TOTP enabled (the factor is opt-in):

| Action | Where |
|---|---|
| removing a protocol from the server | «Модули протоколов → Удалить с сервера» (the final button) |
| disabling a protocol (deletes all its keys and accesses) | «Модули протоколов → Отключить» (the final button) |
| every change of a relay — on/off, host, rename, source IPs, note, the source IP offer | the button on the relay's page or the relay list (a typed step checks the elevation again) |
| what is handed out through a server ([servers.md](servers.md)) — every switch, «➕ Добавить ключи в подписки», «▶️ Открыть снова» / closing it with its keys revoked | the button on the server's page; «✅ Выполнить» and «🚫 Закрыть и отозвать» under the plan |
| deleting a relay (record only included) / together with its keys | «Relay → Удалить» (the final button) |
| wizard: diagnostic dump | start, and the dump file from the history |
| wizard: update the bot | «✅ Подтвердить» of the plan — the code in the same message is the confirmation |
| Relay: issue a pairing code — a new relay or an agent for an existing one | «➕ Добавить relay», «🔗 Подключить агент» |
| Relay: complete a pairing | «🔌 Подключить» (the typed address checks the elevation again) |
| Relay: update a relay's agent | «⬆️ Обновить агент» — the code in the same message is the confirmation |
| Relay: move a foreign sshd override to `/root/attic` ([relay.md](relay.md#a-foreign-sshd-override)) | «🧹 Убрать чужую настройку входа» — the code in the same message |
| Relay: change a relay's ports / target | «⚙️ Порты / цель» (the typed step checks the elevation again) |
| Relay: disconnect the agent | «🔌 Отключить агент» |
| Relay: uninstall on the relay (delete of a relay with an agent, «🧹 Отключить и снять с relay») | the final button |
| Relay: the SSH port — close the old port, keep it, resume, change the port ([host-state.md](host-state.md#a-relays-migration-from-the-bot)) | «✅ Подтвердить закрытие …», «Оставить …», «↩️ Вернуться к переезду», «✏️ Сменить порт» (the typed port checks the elevation again) |
| Relay: bring a relay to the defaults — the input filter on, SSH off 22 ([relay.md](relay.md#bringing-a-relay-to-the-defaults)) | «🛡 Довести до нормы» (the plan) and «✅ Подтвердить» (the run) |
| Resilience: the switch, where the relays stand, the thresholds, the order, the drill, SOCKS5 and the backup subscription address through a relay ([failover.md](failover.md#the-screen)) | the button of each plan, a relay's place, a threshold; the drill: «✅ Начать» |
| Resilience: the DNS names to a spare server and back by hand, a repeat ([failover.md](failover.md#the-dns-names)) | «✅ Да, …» of the confirmation, «🔁 Завершить переключение имён» |
| Resilience: main's service name (origin) | «🎯 Служебное имя main (origin)» (the typed name checks the elevation again) |
| Resilience: the DNS API token | «✏️ Задать токен» (the typed token checks the elevation again), «🗑 Удалить токен» |
| Certificate and DNS: a run of the `cert` mode — adopt, issue, renew, lay out ([certificate.md](certificate.md)) | «🔁 Принять текущий сертификат», «▶️ Составить план», «🔄 Проверить продление», «📦 Разложить заново»; «✅ Применить» of the plan |
| Protocol modules: install a protocol on the server ([protocol-install.md](protocol-install.md)) | «📦 Установить» (the run's plan) and «✅ Применить» of the plan |
| Site: deploy an archive / revert to the kept version ([site.md](site.md)) | «⬆️ Загрузить архив» (before the document; the document checks the elevation again), «↩️ Откатить на предыдущую», and «✅ Применить» of the plan |
| IP change: a run of the `ipchange` mode, accepting a moved address ([ip-change.md](ip-change.md)) | «▶️ Составить план» (also the drift alert's «🌐 Запустить смену IP»), «✏️ Другой новый адрес» (the typed address checks the elevation again), «✅ … — ожидаемый», and «✅ Применить» of the plan |
| IP change: direct links on a DNS name, back to the address | «✅ Перевести ссылки», «✅ Вернуть адрес» |
| IP change: «обновите ключ» to the owners of standalone keys | «✅ Разослать» |
| Domain change: a run of the `domain` mode ([domain-change.md](domain-change.md)) | «➕ Добавить новый домен» (the typed domain checks the elevation again) and «✅ Применить» of the plan |
| Domain change: the finish (the old names stop working) | «✅ Да, завершить» — after its own confirmation with the counter |
| Domain change: «обновите ключ» to the owners of keys with the old SNI | «✅ Разослать» |
| Certificate and DNS: the bot's Cloudflare token | «✏️ Задать токен» (the typed token checks the elevation again), «🗑 Удалить токен» |
| Backup: the full snapshot into the chat ([backup-restore.md](backup-restore.md)) | «📥 Скачать полный бэкап» |
| REALITY rotation: a run of the `reality` mode — key, shortId, both, the end of the grace ([reality-rotation.md](reality-rotation.md)) | «🔁 Ключ и shortId», «🔁 Только shortId», «🔁 Только ключ», «🏁 Завершить переходный период», and «✅ Применить» of the plan |
| REALITY rotation: «обновите ключ» to the owners of links imported by hand | «✅ Разослать» |
| Compromise: the run of the ticked secrets ([compromise.md](compromise.md)) | «▶️ Составить план» and «✅ Применить» of the plan |
| Compromise: the one broadcast of the new links | «✅ Разослать» |
| Xray / Hysteria2: the update of a core ([core-update.md](core-update.md)) | «⬆️ Обновить …» (the plan downloads the release) and «✅ Применить» of the plan |
| OS packages: an upgrade of the main server ([packages.md](packages.md)) | «⬆️ Всё» / «⬆️ Всё, кроме 🔴» / «⬆️ Только 🟢» / «⬆️ Только security» (before the plan) and «✅ Применить» of the plan |
| OS packages: an upgrade of a relay, or of every relay | «✅ Установить» of a relay's plan, or of the plan for all of them |
| OS packages: the mode and the maintenance window | «⚙️ Режим», «🕒 Окно», «⏱ … ч» |
| OS packages: who installs the security updates, and which of them the bot installs without asking | «✅ Поручить боту» / «✅ Вернуть Ubuntu» of the plan, the label buttons of «🔒 Кто ставит security» |
| Restore: a full backup laid over this host | «♻️ Восстановить из бэкапа» (before the document; the document and the key check the elevation again) and «✅ Применить» of the plan |
| Resilience: names, addresses, `fallback-url` (the direct links' host is «🔗 Ссылки на DNS-имя», below) | each button; a typed value checks the elevation again |
| Resilience: broadcast of the new proxy address ([failover.md](failover.md#the-proxies-address)) | «✅ Разослать» |
| Relay: complete a pairing — the relay's host key ([relay.md](relay.md#the-relays-host-key-fingerprint)) | «✅ Совпадает» under the fingerprint (asked again when the code is no longer fresh) |
| Protocol modules: enable a protocol (the backend serves, the firewall opens its ports) | «Включить протокол» of the confirmation |
| WARP: the routes on / off / re-run, the kill-switch ([warp.md](warp.md)) | «🟢 Включить», «Подтвердить» of «🔴 Выключить» / «🔄 Перезапустить» / «🛡 … kill-switch» |
| WARP: the tunnel's config — upload, replace, delete | «📤 Загрузить конфиг» / «📤 Заменить конфиг» (before the document; the document checks the elevation again), «Подтвердить» of «🗑 Удалить конфиг» |
| WARP: the split list and its sources | «➕ Добавить» (the typed prefixes check the elevation again), «✅ Да» of a deletion, «🔄 Применить», a source «✅ Вкл» / «⛔ Выкл» / «➕ Добавить URL» (the typed source checks the elevation again) / «🗑 Удалить», the confirmation of a refresh, the migration and an exclusion, «✅ Применить» of a queued candidate («🚫 Отклонить» needs no code); `/warp_split_add`, `/warp_split_del`, `/warp_split_reload` (the code is asked, then the command is sent again) |
| Maintenance mode: on (with a typed banner or the default one) and off — each messages every user | «🛠 Включить режим обслуживания» (before the banner; the banner checks the elevation again), «Без текста (по умолчанию)», «✅ Завершить и уведомить» |
| Broadcasts: send now, schedule, resume / retry a batch | «Отправить сейчас», «Запланировать» (the typed time checks the elevation again) — the dialog is kept across the code; «Подтвердить» of «▶️ Продолжить #…» / «🔁 Повторить ошибки #…» (stopping a batch needs no code) |
| People: give / take the moderator role | «Подтвердить» of the role change |
| People: block (every key revoked) / unblock a user — a moderator, who has no TOTP, is not asked | «Подтвердить блокировку» / «Подтвердить разблокировку» |
| The routing rules: a profile's save, the default one and delete, the switches, a template's choice ([routing.md](routing.md)) | «💾 Сохранить» under the difference, «▶️ Включить» / «⏹ Выключить» under the plan, «⭐ Сделать по умолчанию», «🗑 Удалить профиль», the choice on a template's card, «🧾 Свой экспорт v2rayTun» (the typed export checks the elevation again) |
| Geo files: giving them out, the version before, your own categories ([geo-files.md](geo-files.md)) | «▶️ Включить» / «⏹ Выключить» and «↩️ Вернуть прошлую версию» under the plan, «💾 Сохранить» under the list, «🗑 Удалить категорию» under the question |
| The own domain of the mini app ([miniapp.md](miniapp.md)) | «✅ Создать запись» and «🗑 Удалить запись и отключить»: the one `CNAME` of the page (`dns_record`); the check of the name and the wait are not gated |
| All-in-One: the bulk run over every subscription | «✅ Выполнить» under the dry run |
| The All-in-One subscription: on and off | «✅ Применить» under the plan, «⏹ Да, выключить» |
| The main server's SSH port: confirm the new port (phase 2 closes the old one) ([host-state.md](host-state.md)) | «✅ Подтвердить: я зашёл на порт …» under the migration message |
| UFW: confirm an armed policy change (the dead-man is disarmed) ([host-state.md](host-state.md#the-firewall-ufw)) | «✅ Подтвердить: SSH отвечает» under the dead-man message |

A correct code **elevates** the user for 5 minutes: inside that window nothing is asked
again. Elevations live in the bot process only — a restart drops them. The prompt
turns into «▶️ Продолжить», which presses the original button again. **In place**
(`require_totp_in_place`: «Обновить бота», «Обновить агент», «Убрать чужую настройку входа») the code is
asked in the same message as the plan, and a correct code starts the action right there — one
message, one confirmation; a wrong one keeps the screen and adds the error, «✖️ Отмена» drops the
prompt. Future dangerous
actions (rotations) register in `DANGEROUS_ACTIONS`
(`bot/totp_gate.py`). Audit (entity `security`): `totp_enrollment_started`,
`totp_enabled`, `totp_verified`, `totp_backup_code_used`, `totp_verify_failed`,
`totp_locked`, `totp_backup_codes_reissued`, `totp_disabled`, `totp_reset_cli`.

### The inventory

`DANGEROUS_ACTIONS` (`bot/totp_gate.py`) has these keys: `protocol_uninstall`, `protocol_disable`, `wizard_dump`, `wizard_update`, `relay_edit`, `relay_delete`, `relay_delete_keys`, `relay_pair`, `relay_connect`, `relay_setup`, `relay_update`, `relay_rollback`, `relay_apply`, `relay_detach`, `relay_uninstall`, `relay_ssh_port`, `relay_harden`, `relay_sshd_override`, `backend_unknown_remove`, `relay_ssh_key`, `relay_reboot`, `fallback_proxy_notice`, `fallback_switch`, `fallback_origin`, `fallback_token`, `fallback_settings`, `relay_failover`, `wizard_cert`, `wizard_protocol`, `wizard_site`, `wizard_ipchange`, `links_to_name`, `ipc_notice`, `wizard_settings`, `wizard_drift`, `drift_keep`, `wizard_repair`, `wizard_protoback`, `rescue_change`, `relay_watch`, `fleet_update`, `wizard_subscription`, `wizard_domain`, `domain_finish`, `domain_notice`, `wizard_backup`, `wizard_restore`, `wizard_rollback`, `wizard_reality`, `reality_notice`, `wizard_compromise`, `compromise_notice`, `wizard_core`, `wizard_packages`, `packages_relay`, `packages_settings`, `packages_security`, `wizard_reboot`, `first_setup`, `dns_token`, `dns_record`, `protocol_enable`, `warp_routes`, `warp_killswitch`, `warp_config`, `warp_split`, `maintenance`, `broadcast`, `user_role`, `user_block`, `bundles_reconcile`, `key_templates_apply`, `server_rules`, `server_close`, `routing`, `ssh_port_confirm`, `ufw_confirm`.

Every staff handler of `bot/handlers` — one that checks `require_superadmin` or
`require_moderator_or_admin` — is either gated (it reaches `require_totp`,
`require_totp_in_place`, `require_totp_message` or `still_elevated`) or listed in
`bot/totp_policy.py` with the reason it needs no code (`view:` — shows or navigates;
`step:` — a step of a dialog whose action is gated; `safe:` — writes nothing a second
factor must guard: a cancel, a dismissal, routine access management a moderator does
too). `tests/test_totp_policy.py` walks every router and fails on a handler that is
neither, so a new handler is classified when it is written. A typed command
(`require_totp_message`) has no button to resume: after the code the bot asks for the
command again. A button inside a dialog (`keep_dialog=True`, the broadcast's
«Отправить сейчас») gets its dialog back after the code. Not in the inventory: the handlers
of a user's own keys, subscriptions, proxy and settings — they check ownership, not a
staff role.

### Disabling

«🚫 Отключить TOTP» needs a TOTP code or a backup code.

### Emergency reset

Lost both the phone and the backup codes: on the host, as root,

```bash
sudo vpn-bot-totp-reset <telegram_id>
```

It asks for confirmation on a terminal (`--yes` skips it; without a terminal `--yes`
is required), deletes the user's TOTP and every backup code in one transaction and
writes the audit row `totp_reset_cli`. The database is `DB_PATH` from
`/opt/vpn-service/.env` — a relative one is under `/opt/vpn-service`, as for the bot (`--db PATH` overrides). The bot reads TOTP state from the
database on every check, so the reset is effective at once; an elevation it still holds
expires within 5 minutes (or `sudo systemctl restart vpn-bot`). Enable TOTP again from
«🔐 Безопасность».
