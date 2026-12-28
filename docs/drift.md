# An update stopped by a check: «⚠️ Что разошлось»

Russian version: [drift.ru.md](drift.ru.md).

Before it changes anything `deploy.sh` compares the server with the repository and stops when they differ: a
unit file edited by hand, other SSH settings, a foreign file that beats a value. The bot used to say one «the
check before the deploy failed», and the way out was in the console only. Now every stop has a code, a plain
text and, where that is safe, a button.

- [The screen](#the-screen)
- [🔧 Привести к репозиторию](#-привести-к-репозиторию)
- [SSH](#ssh)
- [➡️ Оставить как есть и обновить](#️-оставить-как-есть-и-обновить)
- [The stop codes](#the-stop-codes)
- [The alert about the host state](#the-alert-about-the-host-state)
- [Relays](#relays)
- [How it is built](#how-it-is-built)

## The screen

«⬆️ Обновить бота» runs the check first (`CHECK=1`), so everything a deploy would stop on shows at once, in one
list, before a single change. The run's message turns into «⚠️ Обновление остановлено проверкой»: for each item
what it is, which file, what the server has, what the repository has and what each choice costs. A short
difference is in the text, the whole one behind «📄 Различия файлом». The check's own English words are in the
collapsed «Технические подробности». Secrets (REALITY keys, passwords, `secret`, `.env`) are cut out on the
server already, before the log.

The buttons: «🔧 Привести: …» for each item with a fix, «➡️ Оставить как есть и обновить» when every remaining
item can be passed that way, «🔄 Проверить ещё раз», «📄 Лог». Checking again does not run the tests again: the
same commit has been tested ([the Phase 1 stamp](deployment.md#the-phase-1-stamp)).

## 🔧 Привести к репозиторию

The wizard's mode `drift` (`vpn-bot-wizard-drift`), one item at a time: plan → «✅ Применить» (TOTP) → backup →
the change → a check → the restart → a check → an automatic rollback on a failure. The files and the tools
themselves come from the **target commit** of `origin/main`, unpacked into a directory of its own: the checkout
is still the old version before the deploy. The file changed between the plan and the apply — nothing is done, a
new plan is needed. A dead-man (30 minutes) stands all the time: cut in the middle, everything comes back by
itself.

| Item | What it does | What checks it | Broken connections |
|---|---|---|---|
| The Xray configuration | `install-xray` of the target commit: the repository's structure, the server's clients and keys | `xray run -test` before and after; the same ports; the clients are there | Xray restarts, a few seconds; a rollback keeps the keys issued and revoked meanwhile |
| The Hysteria2 configuration | `deploy/hysteria/install-config.sh`: the repository's file with this server's statistics secret | the installer's own checks; the service runs and listens | Hysteria2 restarts, a few seconds |
| A unit file | the new version's file, a restart if the unit ran | `systemd-analyze verify`; the unit runs; the ports that listened listen | depends on the unit |
| A file with the old name | the old one goes to `/root/attic`, the new one takes its place | the same | the unit restarts |
| The SSH settings | the repository's file | `sshd -t`; the ports; your answer (below) | the open sessions stay |
| A foreign file beats a value | the file goes to `/root/attic`, the setting is read again | the value in effect is the repository's, no new differences | none |
| A setting is written but not in effect | it is applied again (`sysctl`, `daemon-reload`, the timer) | the host check | none |
| A file in the way of a switched-off unit | the file goes to `/root/attic` | the item is gone | none |
| The Hysteria2 unit file is a link | a plain file with the same content | the item is gone | none |
| The bot's files were edited by hand | a patch (one more for what only the index has) and the new files go to `/root/attic`, the checkout is clean again | `git status` is empty | none |
| A second working copy holds `main` | the copy lets the branch go, its files stay | the branch is free | none |

No file is ever deleted: `/root/attic/<name>.<time>` stays on the server. After a success there is
«⬆️ Продолжить обновление».

What the bot does not fix:

- **AmneziaWG.** There is no installer: `awg0.conf` holds the users' keys, and merging it with the template is
  not safe. It can only be left as it is.
- **A foreign file outside the directories of settings.** Only a file of `sshd_config.d`, `sysctl.d`,
  `journald.conf.d`, `resolved.conf.d`, `networkd.conf.d` and `<unit>.d` in `/etc/systemd/system` is moved, and
  only one that is not the repository's. `systemd-networkd` is not restarted: that could cut the network, the
  change takes effect at the next reboot.
- **Whatever has its cause elsewhere** (an error of the version itself, the archive of a rollback, the
  permissions): the screen says what to do.

## SSH

Before the change **your** key must be in root's `authorized_keys`, not only the bot's or the agent's. Without
it: refused, nothing changed. After the change `sshd` reads its settings again (no restart, the open sessions
stay), and the bot asks you to log in over SSH in a new window and press «✅ SSH работает». Not pressed within 10
minutes, or «↩️ Вернуть как было» pressed: the previous settings come back. The bot is down at that moment: the
dead-man brings them back.

The mechanism of the SSH port's move is not used here: it keeps **two** ports at once and waits for a login on
the new one, while here the port stays and only the settings change. What they share is the wizard's dead-man and
the check of the personal key.

## ➡️ Оставить как есть и обновить

The update goes through and the shown files stay as they are. It holds for one run and only for what was shown:

- the bot lists what stays and asks for «✅ Подтвердить» (TOTP `drift_keep`);
- the wizard hands the deploy exactly the `ALLOW_*` knob of that item, and with it the difference's code and
  hash (`DRIFT_ACCEPTED`): the knob opens nothing else;
- the hash is compared again before the install. The file changed, or something new differs — the update stops
  again, with a new screen.

What can stay: the configuration of Xray, AmneziaWG and Hysteria2, a unit file, a file with the old name. What
cannot: a configuration that cannot be read, the SSH settings, the host state and all the rest — the deploy has
no bypass for them. When the very same difference was left before, the screen shows the date (the bot remembers
the last 50). There is no «for ever».

## The stop codes

`deploy.sh` prints a line for every stop (`DEPLOY_STOP_CODES`), in `CHECK=1` all of them:

```
[deploy:stop unit_drift] {"file": "/etc/systemd/system/warp-routes.service", "hash": "0123456789abcdef", "text": "…", "host": ["…"], "repo": ["…"]}
[deploy:diff unit_drift 0123456789abcdef] /etc/systemd/system/warp-routes.service
| -ExecStart=…
| +ExecStart=…
[deploy:diff end]
```

| Code | About | Button |
|---|---|---|
| `config_xray`, `config_hysteria` | a protocol's configuration | fix / leave |
| `config_awg` | the AmneziaWG configuration | leave |
| `unit_drift`, `host_file_legacy` | a unit file; a file with the old name | fix / leave |
| `ssh_config`, `host_beaten`, `host_mismatch`, `host_mask`, `hy2_auth_unit`, `dirty_tree`, `branch_held` | [the table above](#-привести-к-репозиторию) | fix |
| `config_unreadable` | a configuration that cannot be read | — |
| `host_file`, `host_latent`, `host_effect`, `host_check`, `ssh_port`, `ufw_plan`, `ufw_listener` | the host state | — |
| `env_optimize` | the line `PYTHONOPTIMIZE` in `.env` | «🧹 Убрать эту строку из .env» ([repair.md](repair.md)) |
| `env_model`, `env_ports`, `model_switch`, `nonroot_setup`, `sudoers` | `.env` and the permissions | — |
| `not_root`, `node_role`, `deploy_args`, `tools_missing`, `app_dir`, `tmp_files`, `venv_missing`, `disk_space`, `log_dir` | the preconditions | — |
| `repo_file`, `unit_invalid`, `unit_hardening` | an error of the version itself | — |
| `rollback_archive`, `rollback_refused` | a rollback | — |
| `relay_release`, `relay_ruleset`, `relay_backup` | a relay | — |
| `ci_pending`, `ci_failed` | [CI](deployment.md#cis-verdict-instead-of-the-suite) still runs for this commit; failed. `file` is the link to the run, `repo` the failed jobs | — |
| `smoke`, `db_migration` | the new version [does not load here; does not migrate a copy of the database](deployment.md#the-smoke-and-the-migration-of-a-copy) | — |
| `other` | a code the bot does not know | — |

The hash is of the difference itself: the same difference, the same hash. A new stop in `deploy.sh` goes through
`phase1_stop` / `STOP="<code>" die`; `tests/test_deploy_stops.py` lets no `die` before Phase 2 pass without a code.

## The alert about the host state

The daily check ([host-state.md](host-state.md)) alerts the superadmins when a setting is beaten or not in
effect. The same buttons are under it now: «🔧 Привести: …» for the files that can be fixed (the same mode
`drift`, with a plan and a confirmation) and «📄 Весь список» — all the last check found, as a file. The button of
an old alert is compared with the last check: the difference is gone — the bot says so.

## Relays

A relay has the same codes and texts in the report of «⬆️ Обновить агент», with «📄 Лог». There are no new
bypasses or fixes through the agent: a foreign SSH file is removed by the button it always had, «Убрать чужую
настройку входа». A stopped relay runs its previous version. The codes come from agent 21; an older one sends the
general text as before.

## How it is built

- `scripts/deploy.sh` — `deploy_stop`, `phase1_stop`, `drift_allowed`; `deploy/drift-report.py` works out the
  short difference and the hash and cuts the secrets.
- The DEPLOY VERDICT block (`scripts/wizard/vpn-bot-wizard-update`, `scripts/vpn-relay-agent`) collects the lines
  into `stops`; `services/deploy_stops.py` reads them in the bot and masks them once more.
- `scripts/wizard/vpn-bot-wizard-drift` — the fix; `services/drift.py` — what this screen may start;
  `bot/drift_views.py`, `bot/handlers/admin_drift.py` — the screens (`drf:*`).
