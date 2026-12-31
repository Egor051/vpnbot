# Time zone and schedule

Русская версия: [timezone.ru.md](timezone.ru.md)

«Админ-панель → 🛠 Обслуживание → 🕒 Часовой пояс» and «🗓 Расписание», for superadmins.

## The time zone

One setting decides the zone of every time a person sees in the bot: the screens, the notices, the
terms of keys, the reports, the send time of an announcement, the upgrade window, the scheduled
reboots, the text about the main server's restarts. It is also the zone of the day a
[stopped subscription](subscription.md#a-stopped-subscription) names. **UTC+3 by default**, shown as «МСК» / «MSK».

- **A button** — an offset from UTC to UTC+12.
- **«✏️ Другой пояс»** — any offset from -12 to +14 (`+5:30`, `-3`), or a name of the IANA database
  (`Europe/Berlin`). An offset is the same all year; a name follows its summer time. The label is
  always the offset in force at the moment shown.
- Where a time is one people plan by, UTC stands beside it: `04:00 МСК (01:00 UTC)`.

**A change moves nothing.** The database, the relays and systemd's timers keep UTC. A key ends at the
same moment, a scheduled announcement goes out at the same moment, the upgrade window opens at the
same moment: only the picture changes. So in a zone with summer time the window stands an hour later
on the clock in summer. The one exception is the period of a traffic quota
([access-limits.md](access-limits.md#the-traffic-quota)): it begins at midnight in this zone.

A typed time (an announcement's) is read in the zone. An hour the clocks skip in spring is refused; of
one that comes twice in autumn the first is taken.

The setting is `display_timezone` of `schema_meta`; each change is in the audit
(`display_zone_changed`). A name the host's zone database no longer knows is shown as UTC+3, with a
warning in the log.

What stays in UTC on purpose: the bot's log, file names of backups, the text of a helper in the
technical details, and an English helper text that says «UTC» itself.

## The schedule

«🗓 Расписание» is one screen of what the servers do by the clock:

- the upgrade window and the packages mode ([packages.md](packages.md#the-modes));
- the scheduled reboot of main and of every relay ([relay.md](relay.md#scheduled-reboot)). Two times with
  an arrow: systemd has the first one until the relay's next update brings the second;
- the scheduled backup: how often, the last one, about when the next ([backup-restore.md](backup-restore.md));
- the update of the geo files, while the bot gives them out ([geo-files.md](geo-files.md));
- main's daily checks. Each starts at a random moment of the interval shown.

### The window and the reboots

A window into which the scheduled reboot of **any** server falls is not accepted: the upgrade and the
reboot get in each other's way, and a server whose reboot is skipped waits five days for the next one.
A server counts as away for 15 minutes from its reboot.

- **Choosing.** «🔧 Окно обновлений» is a list: the length, then the start by the local clock. ⛔ marks
  a start that meets a reboot; pressing it says whose and names the nearest free window. The buttons of
  old messages, which moved the window by a step, open the list.
- **A window that meets one already** (a relay was added or moved since) is shown as a warning with
  «🛠 Исправить: ближайшее свободное окно». The same warning comes under a change of a relay's reboot.
- The bot itself never moves a saved window.
- A relay whose reboot is not known (an agent before 11, no status yet) is listed as unknown and does not
  count.

Taking a window asks for the TOTP code, as the packages mode does.
