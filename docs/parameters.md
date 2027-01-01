# ⚙️ Parameters

The thresholds, intervals and terms that used to be changed in `.env` on the server are changed in the bot:
«🛡 Админ-панель → ⚙️ Параметры». Superadmins only; a TOTP code before they are applied, when it is
on (`wizard_settings`).

`.env` stays the only source of the values: the bot reads it, the wizard's root helper changes it. The database holds
no copy of them, only the draft and the list of the last changes.

## What can be changed

| Group | What is in it |
|---|---|
| 🚨 Аномалии | `ANOMALY_*`: how often to look, over what time, how many networks are suspicious, the pause between messages, revoking without a question |
| ⏳ Сроки ключей | `KEY_EXPIRY_NOTIFY_DAYS`, `KEY_EXPIRY_CHECK_INTERVAL`, `KEY_EXPIRED_KEEP_DAYS`, `KEY_MAX_TRIAL_DAYS` |
| ⏱ Интервалы | the statistics of Xray, Hysteria2 and AWG, the checks of Hysteria2, the relays, the host and its address, scheduled announcements, the backup into the chat |
| 🌐 WARP | the thresholds of the tunnel's monitor, the limits and the mode of the split lists |
| 🔗 Подписка | the update interval, the request limits, [the device limit](devices.md) |
| 🏷 Ссылки | `XRAY_FINGERPRINT`, `XRAY_SPIDER_X_ROTATION_HOURS`, `SERVER_FLAG_EMOJI` |
| 🗄 Хранение | `AUDIT_RETENTION_DAYS`, how many copies of the configs to keep |

The whole list is `config/settings_catalog.py`. It also names the reason for every variable of `.env.example` the bot
does not offer (`NOT_OFFERED`): a secret, a path, a unit's name, an address, a port, the privilege model. No secret is
on the screen, not even as «set / not set».

The address, the domain, the certificate, a relay's SSH port and the protocols have wizards of their own. Their buttons
are on the same screen, and «⬅️ Назад» leads from there back here.

## What it looks like

1. A group: the list «name: value». What differs from the factory value is marked.
2. A parameter's card: what it does, the value now, the factory one, the allowed range, what restarts. Ready values are
   buttons, another one is typed after «✏️ Ввести значение». A time is typed as `5м`, `2ч`, `1д` (`5m`, `2h`, `1d`; or
   `1ч 30м`), a size as `2 МБ`. Where `0` switches something off, the screen says «выключено».
3. The changes gather in a draft, the server stays as it is. «📝 Черновик» shows «before → after» and what restarts.
   «✅ Применить» applies all of it in one run.
4. «↩️ Сбросить к заводскому», for one parameter and for a group: the line leaves `.env`, the default takes over.
5. «🕘 Последние изменения» keeps the last ten. The button of one puts the previous values into the draft.
   A value that was written into `.env` by hand and that the buttons do not have is not brought back: the
   bot names the parameter and leaves it as it is.

When `.env` or the draft changed while the screen was open, «✅ Применить» does nothing and shows the new state.

## What happens on the server

The wizard's mode `settings`, helper `vpn-bot-wizard-settings` (the wizard in general: [wizard.md](wizard.md)). The
parameters of a run: `changes` — which variables to which values, `base` — the start of the sha256 of the `.env` the
bot showed. Which variables may be named, and within what limits, is the table `SETTINGS` of `vpn-bot-wizard-lib`. No
other line of `.env` can be changed by this mode.

- **plan**: builds the new `.env` and checks it with the real `load_settings` in a process of its own
  (`config/settings_check.py`, the python of `.venv`). That finds the links between parameters too:
  `ANOMALY_HYSTERIA2_MAX_CONN` above zero needs the secret of the Hysteria2 statistics. What the bot would not start
  with never reaches the disk. The plan keeps the sha256 of the original file.
- **apply**: another `.env` than the planned one is refused, nothing changed. Then a dead-man, a backup, an atomic
  replacement with the same owner and mode: exactly the chosen lines change, the comments and the order stay. Of a
  repeated key the last line counts, and that one is changed. Then `deploy/service-env.py` cuts the neighbours' files
  `/etc/vpn-bot/env/*.env` again, as a deploy does, and the services that read what changed restart
  (`vpn-bot-subscription`), the bot last.
- **verify**: waits for the line `Run polling` in `bot.log` after the offset remembered before the restart, and for the
  ports of the restarted services. There is no fixed pause.
- **rollback**: the previous `.env` and the services' files from the backup, the same restarts and the same check.

The bot's restart takes about a minute. The users' VPN is not interrupted.

A run that succeeded is written to the audit log (`settings_changed`: the parameter, before, after). What was not
applied stays in the draft.

## A protocol switched off in `.env`

Hysteria2, SOCKS5 and MTProto can be switched off by their `*_ENABLED` flag. On «⚙️ Модули протоколов» such a protocol
is now switched on by a button: the same mode sets the flag, checks the file and restarts the bot, then the bot
switches the module on and opens the ports. A protocol removed from the server cannot be switched on this way: the
button leads to the installation. When Hysteria2 has no domain, the bot says so and changes nothing.

## For a developer

A new parameter is a row of `config/settings_catalog.py` (`load_settings` takes the range and the default from it), the
same row in `SETTINGS` of `vpn-bot-wizard-lib`, a name and a description in both catalogues (`param_<name>`,
`param_<name>_about`) and its description in `.env.example`. A new variable that has no place in the bot is a row with
the reason in `NOT_OFFERED`. `tests/test_settings_catalog.py` finds what was forgotten.

A choice that is taken away moves from `choices` to `gone` of its row: an `.env` that still says it does not stop the bot,
which runs with the factory value and logs a WARNING.
