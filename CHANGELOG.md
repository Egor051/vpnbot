# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- **A page for a browser at the address of a subscription** (docs/subscription.md#the-page-for-a-browser), where there was a
  block of letters before: whether the subscription works and why not, how much traffic is used, till when it lasts, buttons
  that add it to Happ, INCY, v2RayTun, Streisand, Hiddify, Stash, Clash or sing-box, and a QR code. It has no links of single
  keys, so it is no way around the device limit. The apps get what they got before.
- **The support link, an announcement and the link to that page in the apps**
  (docs/subscription.md#the-support-an-announcement-and-the-link-to-the-page): «🔗 All-in-One» → «💬 Поддержка и объявление».
  Happ, INCY and a few other apps show them next to the subscription, after its next update. **After the update none of
  them is set.** While a subscription is stopped, the reason stands in place of the announcement.
- **«⚡️ Авто» for Happ and INCY** (docs/subscription.md#configs-of-xray-auto), a switch on the card of a subscription
  template. **After the update it is off.** With it on, both apps get ready configs instead of links: «⚡️ Авто» first, in
  which the app itself takes the fastest server and leaves one that stops answering, then every key by itself. It chooses
  from the VLESS TCP and VLESS XHTTP · Base keys of every server, eight at most. Such a config does not listen to the rules of
  the `routing` header, so the routing profile and its DNS are written into it. The servers are checked every 30 seconds: up to
  3 MB a day for each key in «Авто», counted as the person's traffic. Any app gets the same configs with `/xray` at the end
  of the address.
- **A subscription in the format of the app that asks** (docs/subscription.md#the-formats). Clash Verge, FlClash and the
  other apps on Mihomo get a config of Mihomo, Stash the same without the XHTTP keys, the official apps of sing-box a
  profile of sing-box. The rest, Happ, INCY and v2RayTun among them, get the same links as before. The address does not
  change; an app that calls itself something else is given it with `/mihomo`, `/singbox` or `/base64` at the end. The
  config has the group «VPN», which the person chooses a server in, and «Авто», which takes the fastest one that answers.
  Everything but the home network goes through the VPN there: the routing rules are not in it. sing-box has no XHTTP, so
  such keys are left out, and when a subscription has no others, the app gets one entry that advises another app.
- **The device limit** (docs/devices.md): how many devices a person may have, for everybody (`DEVICE_LIMIT_DEFAULT`,
  «⚙️ Параметры → 🔗 Подписка → Лимит устройств») and for one person on their card. A place is taken by each device a
  subscription is on, known by the HWID its app sends, and by each single key. A new device beyond the limit gets one
  entry instead of the servers: «Лимит устройств: 3 из 3, отвяжите старое в боте»; the ones that are there keep their
  places. «📱 Устройства: 2 из 3» lists them: a superadmin unbinds any of them, the person one in 24 hours. **The update
  itself limits nobody, it only begins to count.** Before you set the common limit, look at its card: an app that sends no
  HWID gets no subscription then, and the card says which ones your people use. Happ, INCY and v2RayTun send it.
- **«⏸ Приостановить», «⏳ Срок» and «📊 Лимит трафика» on the card of a person** (docs/access-limits.md#the-buttons), the
  first two also on the cards of their subscriptions and keys. A pause lasts until it is lifted, for some days or until
  a date, and the same keys come back. A term grows by days, ends on a date or has no end, for everything a person has
  at once if need be. The quota counts Xray, Hysteria2 and AmneziaWG together, per day, week, month, 30 days or for
  good, and a deleted key does not take its traffic out of the count; when it runs out, the keys and the proxies stop
  until the next period or a higher quota. A moderator pauses and resumes, the rest is the superadmin's. **The update
  itself pauses and limits nobody.**
- **The person gets a message** when 80 % of the traffic quota is used and when all of it is, when the access is paused and
  when it is back, and when the term has changed. They are five new texts in «✏️ Тексты бота», placeholders until you write
  your own.
- **The bot and the app itself say why an access is stopped and when it is back** (docs/access-limits.md#what-the-person-sees).
  A subscription whose keys are all stopped gives the app one entry instead of servers that do not work, «⏸ Закончился
  трафик, вернётся 1 января», and the app asks every hour until the servers are back. A revoked, a deleted and an unknown
  one answer the same empty `404` as before. The bot shows the reason in place of the status, on the subscription, the key
  and SOCKS5, and the traffic limit with what is used of it above the list of keys and in the personal cabinet. With a
  limit the app shows the use of the period and the limit (`total=`); without one it gets what it got before.
- `KEY_EXPIRED_KEEP_DAYS` (30): how long an expired key is kept before it is revoked. In «⚙️ Параметры» → «⏳ Сроки ключей».

### Changed

- «Ключи пользователя» of a superadmin lists the person's subscriptions too, each with a card of its own.
- The answers of the FAQ no longer say that a key cannot be extended: they say who extends it and until when, and what «⏸»
  means. Before a block the bot says that an unblock does not bring the keys back, and that a pause does.
- **An expired key is switched off first and revoked 30 days after its term, not at once.** Until then a longer term
  brings the same key back, and «🚨 Компрометация», the REALITY rotation, a block and the closing of a server treat it
  like a paused one. `KEY_EXPIRED_KEEP_DAYS=0` keeps the old way. Its owner gets one message, when the key is switched
  off. That is a new text: «✏️ Тексты бота» has it among the placeholders until you write your own.

### Fixed

- **VLESS keys with a fingerprint that Xray refuses connect again, and the bot offers no such fingerprint any more**
  (docs/configuration.md#xray-vless-reality). Xray refuses `ios`, `edge` and `qq` in every app since v26.9.9, and the bot
  installs v26.12.22; `android` and `360` never connected. `random` and `randomized` are thrown anew at every start of the
  app, so the same key connected today and not tomorrow. New keys, own key types and `XRAY_FINGERPRINT` now have `firefox`,
  `chrome` and `safari` to choose from. A key issued with one of the others needs no new key: its link carries
  `XRAY_FINGERPRINT` in its place, `chrome` unless you changed it. **A subscription gets the new link at its next update, a
  single key has to be copied from the bot anew.** An own type loses such a fingerprint and keeps its other settings. An
  `.env` that still says one starts the bot with `chrome` and a WARNING in the log. Old apps: with such a server `chrome`
  needs an Xray core of v25.6.8 or later in the app, `firefox` and `safari` one of v26.3.27 or later. The FAQ advises
  Chrome for them, and Edge no longer; an answer of your own in «✏️ Тексты бота» stays as you wrote it.
- A moderator's card of a person no longer says «Ключей нет» of keys the moderator does not see.
- An app that the subscription endpoint asked to come back in some seconds (`Retry-After` of a `429`) and that did exactly so was
  refused once more: the time was rounded down. So was «Слишком часто. Повторите через N сек.» of the bot.
- **Revoking a Hysteria2 key ends every open session of it, not only one** (docs/hysteria.md#an-open-session-after-a-revoke).
  With two devices on a key, the second went on until it reconnected by itself, for days at times: the core ends one
  session per request, and the bot sent one. Now it repeats the request while the key is online: after a revoke, a
  deletion, a block, an auto-revoke and the end of a term. After «🚨 Компрометация» it ends the sessions of the old
  password and leaves those of the new one alone. A revoke no longer waits for the Traffic Stats API; when that is down,
  the sessions end once it is back. The first start after the update also ends what earlier revokes had left open; what an
  earlier «🚨 Компрометация» left open ends with `sudo systemctl restart hysteria-server`. Without
  `HYSTERIA2_STATS_SECRET` nothing changes.
- **A key deleted while the bot reads the traffic no longer fails that reading for everybody.** The log said
  `… background stats collection failed` with `FOREIGN KEY constraint failed`, and the traffic was counted one reading later.
- «Отмена» in a step about a key or a subscription, and a changed fingerprint, show the same card as its button: it had no
  line and no button of the routing rules.

## [3.12.0](https://github.com/Egor051/vpnbot/releases/tag/v3.12.0) — 2026-12-31

### Added

- **The pause of an access, the core** (docs/access-limits.md). A person, a subscription or a single key can be stopped,
  until a time or until it is lifted, and comes back as the same access: the link, the UUID, the password and the
  AmneziaWG address stay. Nobody else's connection breaks. What a backend was not told while it was down is repeated
  every minute. **There are no buttons yet, and the update pauses nobody.**
- **What the bot says to the users is the owner's own text** (docs/user-texts.md): the rules, the greeting, the support
  contact, the answers to requests, the notifications and the FAQ are changed in «📢 Рассылки → ✏️ Тексты бота», in
  Russian and English apart. Before a save the bot shows the whole screen as a user will see it; the previous text comes
  back with one button. The texts are in the database, so in every backup. **An update keeps your texts by itself,
  there is nothing to press**: the users see the same screens. A new installation starts with neutral placeholders.
- **The bot gives every relay its own time of the scheduled reboot by itself** (docs/relay.md#scheduled-reboot). Relays
  paired before the slots existed all rebooted at 01:30 UTC, together. A time you set by hand is never changed; two
  relays set to one time by hand are told once, with the button that separates them.
- **The report after a boot says how many seconds the VPN port and the subscription's took to open**
  (docs/reboot.md), in yellow from 90 s on.

### Changed

- «🚨 Компрометация» and the REALITY rotation change the secrets of the paused keys too, a block and the closing of a
  server take them along. The dashboard, the card of a relay and «Прокси» name the paused ones when there are any.
- **The subscription's port opens within seconds of its start, not after ~20** (docs/subscription.md#start-to-bind-delay).
  The process no longer loads the Telegram library it never used: a tenth of the CPU time, and 117 MB of memory less.
- The broadcasts about maintenance go to every user in the language they chose, not in the admin's.
- The alert about dead upstreams says that it is most likely main itself: the spare servers lead to it too. When only the
  subscription's port is closed, it says that the VPN port answers.

### Fixed

- **Issuing or revoking a key no longer breaks everybody's connections on Xray v26.12.22**
  (docs/deployment.md#open-connections-when-a-key-changes). The bot rebuilt the inbound for every key, and this version
  ends the open connections on a rebuilt one: a call or a download broke for everyone. Now the running inbound takes the
  key in or lets it go, as with a pause. It is still rebuilt for a key with its own shortId
  (`XRAY_MANAGE_SHORT_IDS=true`, off by default) and when Xray did not confirm the change.
- A revoked XHTTP key opens nothing new in an app that is running. Up to Xray v26.11.9 the app could go on in the
  connection it had to the replaced inbound.
- **No «neither main nor any spare server answers» after a scheduled reboot of the main server**
  (docs/failover.md#in-the-bot). The bot used to send the report the relay had written while main was down. Now
  it tells the trouble only when it lasts for 2 minutes and in two different reports; meanwhile it asks the
  relay once a minute, so «works again» comes 1–2 minutes after a recovery, not 10. The bot alone is enough for this.
- **A reboot of main no longer moves a relay in Russia to the spare server** (docs/failover.md#on-the-relay-vpn-relay-failover).
  Failures counted while every upstream was dead, that is while main itself was down, no longer count for a switch, and the relay asks main
  once more right before it leaves. A block of main with a live spare server switches as fast as before. This
  part comes with the relay's update.
- **The deploy's tests no longer leave their files in `/tmp`** (docs/reboot.md). A full test run left about 120 000 of them,
  three runs were kept, and the next boot had to delete them all before the VPN started.

## [3.11.2](https://github.com/Egor051/vpnbot/releases/tag/v3.11.2) — 2026-12-30

### Changed

- **A new server gets Xray v26.12.22 and Hysteria2 v2.14.1** (were v25.10.15 and v2.8.2): with them the closed networks
  hold over UDP completely (docs/hysteria.md#closed-networks-acl). **An installed core stays as it is**: neither a deploy
  nor the installer replaces it, «🧙 Мастер настройки → ⬆️ Xray / Hysteria2» does.

### Fixed

- The REALITY probe of the key rotation and of a core's update answers green again on a server with the closed networks:
  it reads from its own client's log that the handshake passed. It also speaks the client form Xray v26.12.22 asks for.
- The installer reads the key pair as Xray v26.3.27 and newer print it.

## [3.11.1](https://github.com/Egor051/vpnbot/releases/tag/v3.11.1) — 2026-12-30

### Changed

- Xray: a name the core's own DNS does not know, one from the server's `/etc/hosts` for example, no longer opens through
  the VPN (`domainStrategy: ForceIPv4`). Torrents with the plain BitTorrent handshake go nowhere; encrypted ones are not
  recognised.

### Security

- **Clients of the VPN and of the SOCKS5 proxy no longer reach the server's own addresses and private networks**
  (docs/hysteria.md#closed-networks-acl). Hysteria2, Xray and danted refuse one list of networks, by address and by a
  name that points there. AmneziaWG is not part of this change. **Update at once.** The update stops and shows two
  differences, Xray and Hysteria2: press «🔧 Привести» for both, not «➡️ Оставить как есть и обновить», then
  go on with the update.
- **Then update the cores** in «🧙 Мастер настройки → ⬆️ Xray / Hysteria2»: TCP is closed with any version, UDP completely
  only from Hysteria2 v2.9.2 on and with a new Xray (v26.6.27 is checked, v25.10.15 is not enough).
- **SOCKS5 needs nothing**: the deploy puts its rules into `/etc/danted.conf` between two markers, leaves the rest of the
  file as it is and restarts danted if it was running (docs/proxy.md#closed-networks). When the rules cannot go in, the
  deploy says why, changes nothing in SOCKS5 and goes on; the daily host check names the difference until they are there.

## [3.11.0](https://github.com/Egor051/vpnbot/releases/tag/v3.11.0) — 2026-12-30

### Added

- **Events of the decoy site by a schedule, the core** (docs/site.md#events-by-a-schedule). An archive with `_events/schedule.json` and marks
  `<!--ev:...-->` in its pages is a site that changes by itself: maintenance and news appear, go on and end at their
  time, for years ahead. The bot checks the whole schedule before the first page goes out, so a mistake of a year ahead
  stops the plan today; the plan shows how many events there are and when the next and the last change come. The docroot
  only ever gets finished HTML: no schedule, no marks, nothing of a future event.
- `vpn-bot-site-events.timer` (main): every 5 minutes a look at one small file; when an event is due, the pages that
  changed are replaced one by one, atomically, with the mode and owner they had. A page somebody else edited pauses the
  schedule and stays as it is; the `resume` action of the `site` mode makes the pages anew through a plan with the diff.
- The schedule moves with its version: an ordinary archive turns the events off, «↩️ Откатить» brings a version back
  together with its schedule, and a failure at any step undoes both. A full backup has it too. An archive without
  `_events/` is planned, checked and deployed exactly as before.
- **The schedule on «🌐 Сайт»**: how many events, the next and the last change of the pages, whether it runs or is paused
  and why. **«▶️ Вернуть расписание»** while it is paused: the usual run with the diff and TOTP. The screen, the notices
  and the log name no future event.
- **«⬇️ Шаблон сайта»**: a zip with a site to start from, the script that checks and previews it (the engine of the server
  itself), the format of the schedule and a prompt for an AI agent, in Russian and in English (deploy/site-events-kit/).
- One notice to the superadmins when the schedule pauses and one 60 days before it ends.

### Changed

- An archive whose top has a folder `_events/` with anything but `schedule.json` in it is refused. Such a folder used to
  be published like any other.

## [3.10.1](https://github.com/Egor051/vpnbot/releases/tag/v3.10.1) — 2026-12-29

### Fixed

- **The plan of an update no longer promises a wrong time** (docs/fleet-update.md). «⬆️ Обновить все серверы» shows the
  versions and the order; «около …» of a server and «Всё вместе — около …» are gone, as well as «несколько минут» and
  «больше 40 минут» of a relay's own «⬆️ Обновить агент». Since v3.9.0 an update takes about a minute when CI is green
  for the version, and the estimate left out everything under two minutes as no update: it went by an old run of an
  hour, for a server without a history too. How long an update did take is shown beside every finished server as before.
- `fleet_run` in `schema_meta` keeps no `minutes` any more. A run that v3.10.0 began is read and finished: the main
  server is updated in the middle of it.

## [3.10.0](https://github.com/Egor051/vpnbot/releases/tag/v3.10.0) — 2026-12-29

### Added

- **«Все серверы» and «Выбрать…» for a key of a template** (docs/key-templates.md). A key is issued on main and every
  relay in subscriptions with one line instead of two, and a relay added later gets there by itself; or on the servers
  ticked one by one. In a text: `all servers`, `direct + relay:ru1`. «Базовая» is 2 lines now and «Расширенная» 5
  (schema 55): the same keys in the same order.
- **«↕️ Порядок: по серверам / по протоколам»** of a template: whether a client lists all the keys of main, then of the
  first relay and so on, or every key through all its servers. The names of the keys and the keys themselves stay; the
  bot asks before it saves the order of a template in use. On the card, in the editor and in the text
  (`order: by protocol`). Every template there is stays «по серверам».
- **«🔑 Сменить ключ» and «🖥 Сменить серверы»** in «🧱 Состав»: a line is changed in its place, with its name template.
  A button of an old message is refused when the list has changed since, also up / down, the name and the removal.
- **Own key types, the core** (docs/key-types.md; schema 56): a factory key type with settings of the client's side —
  fingerprint, spiderX, the XHTTP mode, padding, POST, `xmux`. They live in the link only: nothing changes on the server,
  and a changed setting reaches a subscription at its next update with no key issued anew. A template asks for one with
  `own:<code>`, next to its base on the same server; the policy of the server asks about the base. `{type}` is the name
  of the type.
- **«🔧 Свои типы ключей»** in «🧩 Шаблоны подписок и ключей» (superadmin): make a type, change its settings one by one or
  as text, copy and delete it. A type somebody has a key of shows «было → стало» first, with how many subscriptions get it
  at the next update and how many single keys have to be copied anew. What the server decides (address, SNI, keys, path)
  is shown and not changed.
- **«📥 Из ссылки или JSON»**: the client's settings of a `vless://` link or of an Xray config become a type. The message is
  deleted before it is read; the address, the UUID and the keys of the link are kept nowhere.
- **«🧪 Выдать себе тестовый ключ»** on the card of a type: an ordinary single key for 24 hours, revoked with one button.
- **Own types in «Создать ключ»**, for the user and for the admin, when the type is for them. A type with a fingerprint of
  its own is not asked for one; its keys say so on their card, and a change of the subscription's fingerprint says how
  many keys kept theirs.
- **An own type as a form in the mini app**: «🧩 Редактор» on its card and «🧩 В редакторе» in «➕ Новый тип». The settings
  stand in groups, each with what it does and the limits of the server, errors are seen at once, a link or a JSON is read
  on the page itself: somebody's address and UUID do not reach the bot. The bot shows «было → стало» and saves only after
  «✅ Сохранить».

### Changed

- **One name for a key everywhere**: VLESS TCP, VLESS XHTTP · Базовый / Мультиподключение / Антисибирский, Hysteria2 —
  in both «Создать ключ» wizards, on the cards, in the plans, in the templates and in the editor. It was `vless`, «XHTTP
  base», «VLESS (HTTP)» by turns. The text of a template is written with `vless-tcp`, `vless-xhttp-base` and so on; the
  old words are read as before. The names in the clients, `{proto}` and `{profile}` are the same.
- **The editor speaks protocol 4**: servers with ticks, the order of the keys, the names above, own key types.
  The page works with a bot of v3.9.0 as well: it shows it nothing new and sends it a text it can read.

## [3.9.0](https://github.com/Egor051/vpnbot/releases/tag/v3.9.0) — 2026-12-29

### Added

- **An update tries the new version on a copy of the database before it stops the bot** (main server). The copy goes
  through the new code's start: the migration, `integrity_check`, the references. When it fails, the update stops with
  `db_migration`, nothing is changed and the live database is not touched. Every update and every check does it.

### Changed

- **The traffic of an account is one number everywhere**: all time, deleted keys included, in GB, as the client app
  shows it. The personal cabinet and the user card had two figures (the second one was «По текущим ключам»), and the
  subscription's screen showed only the subscription's own. Now all three start with «Трафик за всё время: 1148.5 GB»; on the
  subscription's screen what went through its own keys stands below, under «Из них через ключи этой подписки». The
  dashboard writes its traffic in the same units: 3072.0 GB, not 3.00 TB. The count itself is as it was.
- **The percentage of a running operation stands under the stars**, on a line of its own, not beside them: the number no
  longer moves sideways with every frame.
- **An update no longer repeats the tests that CI has passed.** For a commit with a green run on GitHub a server skips
  the suite (more than 40 minutes on 1 vCPU) and only checks that the new version loads there: the bot's modules on the
  main server, the helpers on a relay, which needs neither the test venv nor PyPI any more. While CI still runs the update
  stops with a link and a button to repeat, when CI has failed it names the jobs; nothing is changed in both cases. A
  vulnerability published for a dependency is a warning, not a stop. Without an answer from GitHub, and with
  `FORCE_TESTS=1`, the server runs the whole suite as before
  ([docs/deployment.md](docs/deployment.md#cis-verdict-instead-of-the-suite)). The first update to this version already
  works this way; a relay whose agent is older does not know the new reasons, the bot tells them from its text.
- **CI runs the whole test suite once per pull request instead of three times** (CI only; the bot and a deploy are as
  they were). The jobs `tests` and `tests-host-like` are one: coverage, four workers (pytest-xdist), the deploy host's
  interfaces and ports, a detached worktree. The build of the rollback drill carries a handful of the tests, and the
  drill fails when Phase 1 counts 200 or more. The one-process run under the memory budget (`phase1-rss`) and
  `phase1-oom-e2e` come before every release and when a file they depend on changes.
- **A push to main does not repeat the pull request's run on the same tree** (CI only). The first job, `already-tested`,
  looks for a green run that says it tested this very tree (`scripts/ci_plan.py`); any doubt is a full run. A release
  goes out minutes after its pull request is merged.
- **A new advisory no longer cancels the tests** (CI only): nothing waits for `dependency-audit`.

### Fixed

- The rare «Event loop is closed» next to a test of `hy2_auth` or of the subscription server came from the test before
  it (tests only).
- The tests no longer depend on which of them ran before: the umask and the environment are put back after every one, and
  the network guard fails a run whose access was made in a worker of pytest-xdist (tests only).

## [3.8.2](https://github.com/Egor051/vpnbot/releases/tag/v3.8.2) — 2026-12-27

### Fixed

- **«⬆️ Обновить бота» gets past the tests again.** The update's own setting (`PHASE1_REUSE_STAMP=1`) reached the tests a
  server runs before the installation, and two of them failed because of it. The update stopped before any change.
  deploy.sh now starts its tests without the settings of the deploy that runs them, and a test compares the list with
  everything `redeploy.sh` forwards. The bot, the agent and the relay's helpers are the same as in 3.8.1.
- **A relay's rollback to 3.8.1 no longer stops at the tests.** It ran them with `DEPLOY_ROLLBACK=1`, and 13 failed. A
  rollback to 3.8.0 or older still stops there, before any change: those releases carry the test that fails wherever
  `conntrack` is installed (fixed in 3.8.1).

## [3.8.1](https://github.com/Egor051/vpnbot/releases/tag/v3.8.1) — 2026-12-27

### Fixed

- **A relay can be updated again.** Two tests that a server runs before the installation depended on the server itself.
  One needs a host without `conntrack`, and every relay has it since 3.6.0: the test failed there every time. The other
  read the answer of an earlier check when the server was slow. The update stopped before any change with «тесты релиза
  не прошли на сервере». The bot, the agent and the relay's helpers are the same as in 3.8.0.

## [3.8.0](https://github.com/Egor051/vpnbot/releases/tag/v3.8.0) — 2026-12-27

### Added

- **«↩️ Вернуть»: a protocol the bot removed comes back** (docs/protocol-uninstall.md, «Bringing a protocol back»): files,
  packages, accounts and services return from the backup of the removal, whose sha256 must match; of `.env` only the
  protocol's own switch. A service that does not come up takes all of it away again. A removal that broke off half-way
  offers both ways on: to its end, or back. It used to be a list of commands in the report.
- **«🔧 Собрать модуль AmneziaWG»** under the self-check (docs/repair.md): the amneziawg kernel module is built for the
  running kernel and the newest one installed, kernel headers included, without a reboot. The self-check has an item for
  it, the messages about a blocked reboot have the button «🩺 Самопроверка».
- **One page of what needs no console** (docs/zero-cli.md): what is done from the bot, what the rescue bot does, what
  stays in the console and why.
- **The bot installs a relay itself** (docs/relay.md, «The bot installs a relay»): «➕ Добавить relay» takes the address and
  the root password from the hoster, or the bot's public key pasted at the hoster's when the server is created; the line
  for the console stays as the third way. The server's key is confirmed by its fingerprint first, everything that stands
  in the way is one list, and nothing changes until it is empty. Then one message shows the installation, the pairing, the
  check of TCP and UDP, your SSH key added, the login by password closed, the input filter and the SSH port. It outlives a
  dropped connection and the bot's restart, and «🔁 Повторить» goes on from the step that failed. The password is in memory
  for 15 minutes at most and is wiped as soon as the bot's key works. The hoster's line of the bot's key, a full root
  shell, is replaced with one that runs the relay's agent only. Agent 24 (`setup-status`, `sshd-keyonly`).
  The plan names the server with the fingerprint of its key, and the fingerprint and the comment of every personal SSH
  key that gets there; when the server or the list changes, it takes a new plan.
- **«🌐 Исправить адрес в netplan»** under the self-check: when the working address is not the static one of `/etc/netplan`,
  a run of «🌐 Смена IP» writes the address and the gateway for the next boot (a backup, `netplan generate`, never
  `netplan apply`). An unusual netplan is shown and left alone.
- **«🩹 Доделать» settles packages that conflict** (docs/packages.md): after `dpkg --configure -a` it goes on with
  `apt-get -f install`, simulated first. When apt wants to remove packages, the bot shows the list and asks; it never
  removes 🔴 packages or what its own services need.

- **«🔎 Проверить доступ»** on the page of a relay with an agent (docs/relay.md, «Which server reaches a relay»): the
  main server and the other relays look whether SSH answers at its address, and the screen says who gets there and what
  that means. A new relay is looked at the same way before it is connected: when only a relay abroad reaches it, the
  bot goes through that one by itself; when nobody does, it says whether the server is off, on another port, or none of
  the own servers has a proven way out, with «🔁 Повторить» and «🔢 Другой порт». Agent 23 (`tcp-probe`).
- **The errors of SSH to a relay in plain words**: no answer, an open port with SSH silent, a refusal, no route, a name
  that does not resolve, a key not taken. Each says that the request did not get there and what to press; the words of
  `ssh` are in the folded details.

- **«⬆️ Обновить все серверы»** (docs/fleet-update.md; «🧙 Мастер настройки»): the relays one after another, the main
  server last, with one confirmation (TOTP) and one message. The plan names every server's version now and then, the
  order, about how long it takes, and how many commits the main server gets after the release. After each relay the
  traffic through it is checked. A failure stops the run and leaves the others alone: «🔁 Повторить», «⏭ Пропустить этот»,
  «✖️ Закончить». A restart of the bot, its own update included, does not break it. No OS packages are installed meanwhile.
  A new release, a new commit in `main` or a tag moved to other code stops it before the next server.
- **A new release of the bot is told**: every 6 hours GitHub is asked, one message per version with the beginning of its
  notes and the servers that are behind. On by default, switched off beside the button above. Nothing is updated by itself.

- **«🛟 Бот-спасатель»** (docs/rescue-bot.md): a second bot, with a token of its own and a process that needs neither
  the venv, the database nor the bot's code. It writes to the superadmins when the main bot has not answered for three
  minutes, a hanging one included, with the cause in plain words, and once more when it is back. «📊 Статус», «📄 Лог»
  (both logs, without secrets), «🔄 Перезапустить бота», «↩️ Откатить версию» (the TOTP code when it is on). Off after
  the deploy; the bot offers it once. Connect it under «🛠 Обслуживание → 🛟 Бот-спасатель». It is part of the full
  backup, of «🚨 Компрометация», of the self-check, and `vpn-bot-totp-reset` knows it.
  The buttons that change something are signed for one superadmin, one message and five minutes: a forged one does nothing.
- **«🛟 Следить за main» on a relay abroad** (docs/rescue-bot.md, «When the server itself is off»): the relay looks at
  the main server once a minute and, after five minutes in a row without an answer, writes to the superadmins in the
  rescue bot's name: the server is gone, or it answers and the VPN on it does not. One message when it is back, with the
  duration, one reminder after a day. Off until the owner switches it on; it needs the rescue bot and agent 22. The
  relay only sends. The token reaches it on stdin and is deleted when the watch is switched off or the agent detached.
- **A rollback of the version repairs the bot's libraries**: a `.venv` that is gone or damaged is built anew instead of
  stopping the rollback.

- **The subscription is switched on and off from the bot** (docs/subscription.md): «🔗 All-in-One» is there while it is off
  too. «✅ Включить подписку» checks the name of the links, the certificate, a free port and the new `.env`, and shows
  all that is missing in one list or the plan; after a confirmation (TOTP) it installs and starts the service, opens the
  port, restarts the bot and makes a TLS handshake, and puts everything back when a step fails. «⏹ Выключить подписку» says
  how many subscriptions stop updating, and keeps their address for the next time. The relays do not judge the main server
  by the port of a subscription that is off, and drop it. Nothing else changes after the deploy by itself.

- **«🔧 Починить» under the self-check's report** (docs/repair.md), its daily alert and the report after a boot: a
  button for each red or yellow item that can be repaired. A failed service of the bot is started (one that is not the
  bot's only loses its mark; SSH, the network, the resolver, dbus and `even-day-reboot.service` are never started), file
  permissions, the bot's installed programs, the firewall, WARP and its split routes, disk space, the obsolete lines of
  `.env`. A plan first, one confirmation (TOTP), then only that item is checked and the same message shows the report
  with it replaced.
- **The self-check looks at `/` itself** (`root_dir`): with other permissions than `0755 root:root` every service that
  does not run as root is down. A failed service now comes with the last lines of its journal, without secrets.

- **«⚠️ Что разошлось»: an update stopped by a check is settled from the bot** (docs/drift.md). `deploy.sh` stops
  before any change when the server differs from the repository; the bot used to say only that a check had failed, and
  the way out was in the console. Now «⬆️ Обновить бота» shows every stop at once, before «apply»: the file, what the
  server has, what the repository has, what each choice costs; the whole difference as a file, without secrets.
- **«🔧 Привести к репозиторию»** (TOTP): the Xray and Hysteria2 configurations, a unit file, the SSH settings, a
  foreign file that beats a value, files of the bot edited by hand and a few more are brought to the version of the
  target commit — a backup, a check, the restart, a check of the ports and the clients, an automatic rollback.
  Nothing is deleted: a file that has to go moves to `/root/attic`. After a change of the SSH settings the owner has
  ten minutes to log in and press «✅ SSH работает», otherwise the previous ones come back.
- **«➡️ Оставить как есть и обновить»** (TOTP) for the protocol configurations and the unit files: for one run and only
  for the difference that was shown — its hash is compared again before the install (`DRIFT_ACCEPTED`).
- **The alert about the host state has the same buttons** and the whole list as a file, instead of a path on the
  server. A relay's failed update names its stops in the same words (agent 21).

- **«⚙️ Параметры» in the admin panel** (docs/parameters.md): 46 thresholds, intervals, terms and limits of `.env`
  are changed from the bot — what each does, its value now and by default, the allowed range, what restarts. Changes
  gather in a draft and are applied in one run (TOTP): the new file is checked by the real `load_settings` before it
  reaches the disk, exactly the chosen lines change, and the previous file comes back when the bot does not start with
  it. «↩️ Сбросить к заводскому» for one parameter and for a group, the last ten changes with a way back. Secrets,
  paths, addresses and ports are not there; the address, the domain, the certificate, a relay's SSH port and the
  protocols are a button away.
- **A protocol switched off in `.env` is switched on by a button** on «⚙️ Модули протоколов»: the text that asked to
  edit `.env` is gone.
- **Xray, AWG and SOCKS5 come back by themselves after a fault** (docs/operations.md, «A backend in trouble»). A
  backend the bot marked as degraded refused new keys and revocations until the bot was restarted. Now the start's
  reconcile is repeated after 1, 2, 5 and 10 minutes, then every 30; a unit that is down is started (three times an
  hour at most), a running one is never restarted. The superadmins get one message about the fault and one about
  its end. «🔁 Проверить сейчас» on «🔍 Диагностика серверов» does it at once.
- **«🗑 Убрать из конфига»** (TOTP): a client in the Xray or AWG config that no key of the bot owns is named in the
  message and removed at the button, with the usual backup, check and rollback. The bot removes none by itself.
- **«🔁 Снять оставшийся доступ»** under a block that could not revoke everything, and **«🔁 Снять оставшиеся
  записи»** under a protocol that was not switched off completely: the rest is revoked at the button.

- **«🔔 Уведомления» on «📦 Пакеты ОС»** (docs/packages.md#notifications): what the bot writes about by itself, apart
  from what it installs and from who installs the security updates — everything, one message a day about all
  servers with the important news at once, only the important, or nothing. While the bot installed the security
  updates, the notices could not be switched off at all. Under each one: «🔔 Настроить» and «✅ Ок» (deletes it).
- **What went wrong last is on the packages screen** with ⚠️: a run that failed or whose end is unknown, a relay
  without traffic after it, a scheduled reboot that was skipped — until the next run goes well.
- **«✅ Ок» under every message the bot sends by itself** (docs/operations.md): the alerts and notices to the
  admins, the notices to a user, every broadcast and every answer that ends a dialog. It deletes the message
  and does nothing else — a typed step, the live panel and a config on the screen are left alone — and works for
  a blocked user and during maintenance. Only the anomalies, WARP and the packages could be closed before; the
  buttons under old messages still work. A message older than 48 hours, which a bot may not delete, turns into
  «✅ Прочитано». Under a broadcast the button is in the reader's language and deletes their copy only.

### Changed

- **No text of the bot sends to the console any more** but for the cases listed with a reason in
  `i18n/console_allowed.txt`: the hints about failed programs, the WARP alerts (now with «🩺 Самопроверка» and
  «📡 WARP-туннель» under them), the confirmations of the SSH port and of the firewall, a protocol that did not switch. The
  list has no place for «later» any more: `tests/test_no_console.py` refuses it.
- **«🛰 Relay» and «⚙️ Параметры» are on the first page of the admin panel**: every new screen is at most three taps away
  (`tests/test_three_taps.py`). «🛰 Relay» stays in «🧩 Протоколы и маршрутизация» too.
- **«🛡 Отказоустойчивость» switches itself on** (docs/failover.md#it-switches-itself-on), on servers that already run
  too: the relays' own choice once there is a relay in Russia and one abroad, the DNS names once the token and the
  origin are there. It moves no name and no relay's traffic, changes no threshold and leaves SOCKS5 through a relay
  off. One message says what is on, what is not ready and why. The subscriptions' backup address is offered in it with a
  button, after what a relay can do with it; it is not added by itself.
  «⏹ Выключить» is remembered: after it nothing is switched on before «▶️ Включить» — also when it was pressed before
  this update (the audit tells).
- **The bot asks once where a new relay stands**, in Russia or abroad, with the country of its address as a hint.
- **«▶️ Включить» is on the resilience screen only after «⏹ Выключить».** While something is missing the screen says
  «Включится само, когда: …», with the button of that setting. «Перевести имена?» is asked only while everything is off
  by hand.
- **One view of progress everywhere** (docs/wizard.md#progress-one-view): ✅ 🔄 ⚪ steps with a counter, and stars
  that move by themselves every 3 s with the percentage beside them. There were three: the list of steps, «Состояние:
  ⏳ выполняется (шаг: …)» for the packages, the self-check, the dump, the certificate, the backup, the rollback and
  the reboot, and a line «⏳ …» that stood still or a toast over a silent screen for the relays, the failover, WARP,
  the modules, DNS, keys, broadcasts and the reading screens. What ends within a second shows nothing in between.
- **The packages' own steps are shown on main as on a relay**: repair, checks, the lists, installing 12/46, the
  services, the check after.
- **Broadcasts count their recipients while they go**, those to the keys' owners after a move of the server too.
- **The packages tell only what is important by default, on servers that already run too**: an installation the bot
  started failed or its result is unknown, no traffic through a relay after it, a scheduled reboot skipped or
  blocked, security updates about to go back to Ubuntu or given back. «Все» brings the rest as before. A run an
  admin started always reports in its own message.
- **The packages mode has two values, «вручную» and «security — сам, в окне».** The earlier «выкл», «только
  уведомлять» and «по подтверждению» read as «вручную»; nothing is installed by the change, and who installs the
  security updates stays as it was.
- **«Подтвердить» of the SSH port move (main and a relay) and of the firewall change turns its card into the
  result**, also when the TOTP code was asked in between. It left the card with its button and wrote a second
  message. A card that nothing waits for any more is left with «✅ Ок» only, and one older than 48 hours can be
  confirmed.

### Fixed

- **What the bot asked to set right by hand it now does itself**: «⚙️ Модули протоколов» fills the lines missing in `.env`
  from an Xray configuration that is kept; «🔑 Ротация REALITY» repairs a configuration whose key is not the one in
  `.env`; «🌐 Смена домена» takes a site with its names in several `server_name` lines; a relay that is removed gives the
  security updates back to Ubuntu even when its helper fails.
- **A quote inside a value of `.env` (`Bob's`) no longer takes the lines after it into a service's environment
  file**: `deploy/service-env.py` opens a quote only where systemd does, at the start of a value.
- **The subscription learns about a new address, domain or REALITY key at once.** «🌐 Смена IP», «🌐 Смена домена»,
  «🔑 Ротация REALITY», «🚨 Компрометация», the installation of a protocol and «♻️ Восстановление» changed `.env`, but
  the subscription server reads a file of its own (`/etc/vpn-bot/env/subscription.env`), which only a deploy rebuilt:
  until then the subscriptions kept the previous values. These modes now rebuild it as the deploy does.
- **An unknown client found at the start was reported as a general failure of the reconcile**: the reason was
  overwritten right after it was found.
- **A new error of a backend can no longer be wiped by a check that began before it**: a mark is taken off only by
  a check that saw this very mark.
- **A text of the bot no longer sends to the console where a button does it.** Packages left half-done by an
  interrupted run are answered with «🩹 Доделать», on main and on a relay, and the button is under the message:
  a relay's blocked plan, a refused upgrade, any wizard run they stopped. «Подробности — в логе» names «📄 Лог»;
  an agent too old for the update log or for the TLS name says «⬆️ Обновить агент»; a relay without traffic after
  its upgrade has «🛰 Страница relay» in its report. The texts that still ask for the console are listed with the
  reason in `i18n/console_allowed.txt`, and `tests/test_no_console.py` refuses a new one.
- **A long step no longer looks hung**: the wizard's message changed only when the helper said something.
- **A 429 or a lost network does not send the progress again as a new message**, and a late frame does not cover
  the report. A report Telegram did not take is kept and sent when it answers.
- **After a restart of the bot, and when a run is opened again from the menu, its progress goes on in that message.**
- **A broadcast resumed after a restart counts from where it stopped**, not from 0.
- **The list of updates is not told again because an installation made it shorter.**
- **A report of a packages run that Telegram did not take is kept and sent later**, with the time it happened.
  The end of a run on a relay was lost then.
- **The report of the bot's own packages run on main named it a self-check with deviations.** It says what was
  installed, or that the installation failed and where it stopped.

- **«Отправьте …» goes away once it is answered, everywhere** (bot/input_prompt.py). Seven typed steps deleted
  their prompt, the others left it in the chat: the names of a certificate, the Cloudflare tokens, the DNS
  records, the relays, the templates, the routing and the rest. One mechanism does it for every typed step now,
  a new one included: with the prompt go the refusals of a wrong input and the outdated screen above it.
  A wrong input still leaves the prompt with «Отмена».
- **Answers that ended a typed step without any button have one**: an expired TOTP confirmation, «Уже идёт
  запуск», an added WARP source.
- **«⬅️ Назад» leads to where the screen was opened from** (bot/nav.py). «📦 Пакеты ОС» → «🗓 Расписание» →
  «⬅️ Назад» opened «🛠 Обслуживание». The way in now travels in the buttons of the message, through the
  maintenance window, the time zone, a typed zone, «🛠 Исправить» and the TOTP code; the button says
  «⬅️ Пакеты ОС» or «⬅️ Назад». The same for the other screens with more than one way in: the window opened
  from «🔒 Кто ставит security», «💾 Бэкап», «📋 Заявки», «🧪 Пробные», «🔍 Диагностика», «📜 Логи действий»,
  «🖥 Серверы» and a server's page, the Cloudflare token, a run opened from the wizard's history. The result of
  a certificate, protocol, site, backup or restore run offers the screen it was started from. A button from
  before leads where it led.

## [3.7.0](https://github.com/Egor051/vpnbot/releases/tag/v3.7.0) — 2026-12-25

### Added

- **Certificates cover `*.<domain>` by default** (docs/certificate.md). The first setup, «🔐 Сертификат» and the
  domain change ask for the server's domain and its wildcard; names the wildcard covers are left out of the
  request, and the plan lists them. A server whose certificate has no wildcard is offered «🔐 Выпустить с
  *.<домен>» once; nothing is issued without «✅ Применить».
- **A trial before every real issue.** The same names are issued at Let's Encrypt's staging CA in a directory of
  its own that is removed afterwards. When that fails, the real issue is not started and the weekly limit is not
  spent.
- **The check after an issue looks at what the services serve**: the serial nginx and the subscription server
  answer with, Hysteria2's process newer than its files, the files' owners and modes, every planned name in the
  SAN, and a strict TLS connection to every address clients are given. A certificate failure restores the
  previous one; an address that does not answer is a warning.
- **The self-check finds a name clients are given that the certificate does not cover** (`cert:names`).
- **No locked templates** (docs/key-templates.md, schema 51). «Базовая» and «Расширенная» can be renamed,
  changed and deleted like any other, with «↩️ Вернуть заводской вид» on their cards. As long as nobody
  changes them, their subscriptions are served byte for byte as before. A template in use is deleted together
  with a move of its subscriptions (plan, TOTP, then in the background), the default one after another became
  the default, the last one never.
- **A new template starts empty or from a factory composition**, which is there even when «Базовая» and
  «Расширенная» are changed or deleted.
- **Descriptions on «Выберите вид подписки»**: up to 500 characters with line breaks, bold, italic and links,
  Russian and English apart, `{protocols}`, a preview of the whole screen before the save.
- **A bulk change of subscriptions goes on after a restart of the bot**, in the same message.
- **Templates as text** (docs/key-templates.md). «📝 Редактировать текстом» sends a template as a message and a
  `.txt` file and takes either back; «➕ Новый шаблон» → «📝 Из текста» starts from a sample. Every error is
  listed with its line, then the difference, the names in the client and one «✅ Сохранить». A text made from an
  older state is never saved silently. The placeholders and the single keys are edited the same way.
- **«🖥 Серверы»** (docs/servers.md, schema 52): one page for main and one for each relay says what is handed out
  through it — in subscriptions, hidden in which templates, single keys for everybody / admins / nobody, which
  protocols. The switches delete no key and are reversible; one that would leave subscriptions empty is refused.
- **«🚫 Закрыть сервер и отозвать ключи»**: a plan that names who would be left without access, TOTP, handing out
  forbidden first, then the revoking in the background, which goes on after a restart. A subscription keeps its
  link and is never left empty. The owners of revoked single keys can be sent one notice with a replacement.
  «▶️ Открыть снова» hands out as before.
- **«🧩 Сделать личный шаблон из этой подписки»** on a subscription's card: a template of the keys it has, for it
  alone. Its keys and its link stay.
- **The failover without the role «hub»** (docs/failover.md, schema 53). The bot chooses the spare server
  itself: the first live relay abroad by the admin's order, and the next one when it dies. One switch turns on
  both halves: the relays in Russia choose their upstream, the bot moves the DNS names.
- **The DNS names return to main by themselves**: only after the relays in Russia got TLS and 32 KB of data from
  main by its origin name for the whole wait (6 hours by default). No data or a doubt is not a «yes».
- **Every relay abroad is ready to be the spare**: it forwards to the origin, with the VPN's and the proxies'
  ports open, and lets the bot through to the relays in Russia. The bot keeps it so.
- **The scheme of the traffic is checked before every change of an upstream** (services/relay_topology.py): a
  relay abroad goes straight to main, one in Russia to main or to one relay abroad, never in a loop.
- **Agent 17**: `failover-pin` (an upstream is called by its own name, the traffic stays) and `probe deep=1`.
- **«🛡 Отказоустойчивость», one screen** (docs/failover.md) instead of «Режим фолбэка» and «Роли и failover»: one
  switch, the way of every relay now, and «если упадёт main / he2 / he3 / ru1, то …» worked out from the
  configuration, with ⚠️ where there is no other way. Thresholds, names, the DNS token, addresses, the backup
  subscription address and the proxies through a relay are in «⚙️ Дополнительно». Old buttons open the new screen.
- **«🧪 Учебная проверка»**: a relay in Russia goes through the spare server for 2 minutes and comes back, with a
  report. The relay itself ends the drill, so it comes back without the bot too (agent 18, `failover-drill`).
- **Risk labels of OS packages** (docs/packages.md). Every package has a label with its reason — 🔴 the kernel, glibc,
  systemd, dbus, SSH, the network, amneziawg; 🟡 TLS, nginx, SQLite, Python, what a running service has loaded, a new
  major version or epoch; 🟢 the rest — and the plan shows `installed → new`. «🏷 Метки» sets your own label.
- **Four sets: «Всё», «Всё, кроме 🔴», «Только 🟢», «Только security»**, with a plan before the start on a relay too. A
  package that needs one of a higher label is left out with its group and named, never installed silently.
- **«🤖 Скопировать для нейросети»**: a ready question about the updates, without addresses, domains, tokens or names.
- **Agent 19**: `pkg-plan`, the sets by label and the admin's labels.
- **«🔒 Кто ставит security»: Ubuntu or the bot** (docs/packages.md). Ubuntu, as before, until you choose. The bot's
  choice switches off only unattended-upgrades' automatic installation, with one file of our own in
  `/etc/apt/apt.conf.d` on main and every relay; the package stays, and neither a deploy nor an upgrade resets it.
  A relay that cannot be reached gets the choice later.
- **A guard on every server, without the bot** (`vpn-pkg-security.timer`): when security updates wait and none was
  installed for 7 days, the server gives them back to Ubuntu; the bot reminds before and tells after.
- **What the bot installs without asking** is set by label: all, all but 🔴 (the default), only 🟢.
- **«🧭 Маршрутизация»: routing rules in the subscription** (docs/routing.md, schema 54). Which sites the app opens
  direct, which through the VPN and which not at all, sent in the `routing` header in the form of the app that asks:
  Happ, INCY, and v2rayTun when switched on. **Off after the deploy**, with one ready profile. The body of a
  subscription does not change, an unknown app gets no header, and a broken profile never breaks a subscription.
- **Profiles by buttons, as text or from a `happ://routing/…` link**, shown in words; an import and an export keep
  every field. A template can choose another profile or none, a person switches the rules of their own subscription
  off on its card, and a single key gets them as a link and a QR code.
- **«📦 Geo-файлы»: `geoip.dat` and `geosite.dat` from this server** (docs/geo-files.md). The bot downloads the
  originals with a check of the sha256 and gives out small files with the categories the rules use: about 430 KB,
  not 28 MB. The subscription server sends them at an address with a random secret. **Off after the deploy**;
  without ready files the profiles keep the links to GitHub.
- **The files follow the rules.** They are built anew when a profile changes, once a week by the schedule or by
  «🔄 Обновить сейчас»; anything wrong leaves the former ones, and the previous version can be brought back. A
  category that does not exist is an error when the rules are saved.
- **Your own categories (`geosite:my-…`), «🔍 Проверить раздачу» straight and through every relay, and «🔎
  Проверить домен или IP»**: which category has a site and where the rules send it.
- **«🧩 Редактор»: the templates in a page inside Telegram** (docs/miniapp.md). Keys to drag, the key and the route from
  menus, placeholders at hand, a preview and the errors in place. The page (`miniapp/`) stands on GitHub Pages,
  gets the template behind the `#` of its address and sends the text back; the bot reads it like a text typed by
  hand and shows the difference before the save. The button is there only while the bot sees that the page opens,
  is this one and fits its version; the text and the file work without it.
  **The owner switches Pages on once**: Settings → Pages → Source: GitHub Actions.
- **An own domain for that page, by a wizard** (optional): the name is checked, GitHub first, then the `CNAME`
  through the bot's Cloudflare token or by hand; the bot waits for the certificate up to a day, also over a restart,
  and switches by itself. The way back deletes only the record the bot made.
- **Agent 20**: `pkg-security`, the sets `security-nored` and `security-green`.
- **Releases make themselves** (`.github/workflows/release.yml`, `scripts/release.py`, docs/releasing.md).
  When a merged release PR passes CI on `main`, the workflow publishes `vX.Y.Z` on that very commit: the
  Russian text of `docs/releases/vX.Y.Z.md`, `install.sh` and `SHA256SUMS`. The tag appears last, when the
  finished draft is published, so a failure on the way leaves nothing the servers could see. A commit
  merged after the release one does not move the tag. `Run workflow` repeats a failed release, or shows
  what would go out (`dry_run`, on by default).
- **An audit of the English texts in the Russian bot** (`scripts/service_phrases.py`,
  `docs/service-phrases.tsv`). The root helpers, the relay agent and the deploy scripts answer in English,
  and the bot shows that inside Russian messages. The script finds every such phrase in the sources, with
  the bot's own English answers to them, the state, step and reason codes, the service errors without a
  catalogue key and the English words of `i18n/ru.py`; the table says where each is shown and what the
  reader will see instead. `i18n/keep_english.txt` lists the terms that stay English.

- **Answers of the root helpers and the relay agent in the reader's language** (`services/service_text.py`,
  `i18n/service_ru.py`). A helper sends a code with its arguments and the bot says the phrase; an answer
  without a code (a relay with an older agent) is recognised by its text. What the bot does not know becomes
  a general phrase or the usual cause (no disk space, DNS, a busy apt, a rejected Cloudflare token), and the
  source text goes into a collapsed «Технические подробности» at the end of the message, so no cause is
  lost. The states and steps of the packages report, the relay card and the wizard have names. Logs and the
  audit keep the English text.
- **The relay and packages screens are in Russian** (`vpn-relay-agent`, `vpn-relay-failover`,
  `vpn-relay-netcheck`, `vpn-pkg-update`). Their answers, `update.json` and `run.json` carry codes, and the
  relay card, «Обновить агент», the input filter, the SSH port, «Роли и failover», the network alerts and
  «Пакеты ОС» say the state, the cause and what to press: «✅ Уже стоит последняя версия (v3.6.0)» instead of
  `noop — already at or past v3.6.0`. A relay with an older agent reads the same before its update.
  `tests/test_russian_screens.py` renders these screens and fails on an English word outside the terms.
- **The wizard is in Russian** (`vpn-bot-wizard-*`, `vpn-bot-cert`, `vpn-bot-site`, `vpn-bot-ssh-port`,
  `vpn-bot-ufw-apply`, `vpn-bot-protocol-install`). Plans, progress, findings, failed steps and results of
  every mode carry codes: the certificate, the site, the domain and the IP, the backup and the restore, the
  protocols, Xray and Hysteria2, the keys, the reboot and the packages; so do the notes of the first setup and
  the plan and report of «Удалить с сервера». A finding is titled with the name of its check («открытые
  порты» instead of `listeners`), and the block of `deploy.sh` is one sentence with the block in the details.
  `tests/test_russian_wizard.py` shows 250 answers of the helpers in Russian, with their codes and without.
- **Deploys, diagnostics, WARP, the proxies and service errors are in Russian.** A failed deploy says the cause,
  the step and what the host check found, with the lines of its log in the details; the host check's alert says
  «перебито другим файлом» instead of `BEATEN`. The diagnostics, the proxy screens, the WARP panel, its sources
  and history, and the anomaly alerts have no English statuses. 84 service errors that showed their log text got
  a catalogue string. The English words of `i18n/ru.py` are translated and some buttons have new names:
  «Завершить grace» → «Завершить переходный период», «Перенести manual → feed» → «Перенести в источники»,
  «Security на всех relay» → «Безопасность на всех relay», «Диагностика backend» → «Диагностика серверов».
- **English stays out by tests** (`tests/test_no_raw_answers.py`, `tests/test_russian_admin_screens.py`;
  the rule is in CONTRIBUTING.md). A helper's text put into a message as it is, a service error without a
  catalogue string, an English word in `i18n/ru.py` outside `i18n/keep_english.txt` or a Russian literal in the
  code fails the tests.

- **A queue for the relays' packages, «🩹 Доделать» and fresh numbers** («📦 Пакеты ОС», docs/packages.md).
  While one relay is upgraded, another start says which one and offers «➕ В очередь»: no relay twice, the
  hub last, kept across a restart of the bot. After an upgrade that broke off, «🩹 Доделать» runs
  `dpkg --configure -a` and the upgrade again (a relay needs agent 16), and a scheduled reboot that would come
  before it is skipped and told. «🔄 Проверить сейчас» works for main too, every host shows how old its check
  is, and «🔃 Обновить экран» reads the menu again.

- **One time zone for the whole bot, and a schedule screen** («🛠 Обслуживание» → «🕒 Часовой пояс»,
  «🗓 Расписание»; docs/timezone.md). Every time people see or type is in one zone: UTC+3 by default, another
  offset or an IANA zone by a superadmin. It was Moscow time on some screens and UTC on others. Storage and
  timers stay in UTC, and a change of the zone moves no key's term, announcement or window. The schedule shows
  the upgrade window, the scheduled reboots of main and every relay, the backup and the daily checks.
- **The upgrade window is a list, and never meets a reboot.** A window into which the scheduled reboot of any
  server falls is refused with the nearest free one; a saved one that meets it shows a warning and «🛠 Исправить».

### Changed

- **The packages of several servers go in a safe order**: a relay abroad nobody else goes through first, the one
  that carries the others last, main after them; after each relay its traffic is checked, and the queue stops when it
  no longer passes.
- **The mode «авто security в окне» says when it does nothing**: «ничего не делает: security ставит Ubuntu». Its
  runs that find nothing are silent, and those on main that installed something are reported.
- **An address the certificate does not cover is no longer given to clients**: the subscription's backup address
  and the `fallback-url` through the external relay. It is given by itself once a certificate covers it, and
  while the certificate cannot be read the previous decision stands. The check from Russia and its alert lead
  straight to the plan of the reissue.
- **A relay has only a place, «в РФ» or «за рубежом».** The update moves nobody: the former hub is the spare in
  use, a relay in Russia keeps its way and goes to the straight one by the ordinary rule of the return.
- The proxies' ports on the relays abroad are optional and always open; «🔁 Довести прокси до hub» is not needed.
- «Дополнить все подписки по текущим настройкам» is «🔄 Синхронизировать подписки с настройками»: it removes
  keys too, and a plan that does lists the servers and the protocols that go.
- «📋 Копировать» copies the template on the card; «➕ Новый шаблон» no longer copies the default one.
- The self-check's messages `wizard_item_*` moved to the common catalogue as `svc_*`: one way to translate
  what a helper says, not two.
- `release-installer.yml` is the spare way now, for a tag made by hand; both workflows build the files with
  `scripts/release.py installer`. It refuses a tag that has a draft release.

### Removed

- «Перевести все подписки в базовый вид»: use «↪️ Перенести подписки» on a template's card. An old button of it
  answers so.

- «🛟 Сделать hub» / «🛟 Снять роль hub» and `relays.role`: the bot chooses the spare server. The old buttons lead
  to the screen.

### Fixed

- **«🌐 Сайт» works with a second vhost on 127.0.0.1:8443**, such as an API next to the site (docs/site.md). It
  refused because there were two. The site is the one with a `root`, then the one named like REALITY's SNI,
  then `default_server`; when that is not exactly one, the refusal lists the candidates. The domain change
  and the protocol install follow the same rule, and the screen shows the vhost it picked.
- **A relay in Russia said «main» while it went through the hub**: its main upstream was a name the bot itself
  pointed at the hub. The upstream is the origin now, and the screens show the actual address.
- **The relays in Russia could not be managed when no relay abroad answered**: the bot now asks them directly.
- **The description of «Базовая» and «Расширенная» is shown to users.** It was saved and shown on the admin's
  card only; the choice screen always had the automatic text.
- **The note about relays promised a copy of every key through every relay** to all templates at once. It is
  counted from the real composition now, and stands under each template when they differ.
- **A refused start of a relay's packages is seen.** «⏳ … запускается — отчёт появится здесь» stayed for ever
  when the start was refused: the reason went into a second answer to the button, which Telegram does not
  show. The reason now takes the place of that text, here and in the other screens that work this way; an
  error after a button was answered is a message everywhere.
- **«Не удалось» about an upgrade that went well.** While systemd itself was upgraded, `is-active` did not
  answer, and the bot took that for a dead unit. Only `inactive` or `failed`, with the upgrade's process gone,
  3 times in a row over a minute, is an end now — for the packages, a relay's update and main's wizard. A
  verdict that comes later corrects the message and the audit.
- **An upgrade that breaks says where and why**: the step, the packages done, the last lines of the log and
  what ended the unit, also after an exception inside the engine. It pointed at `journalctl` before.
- **«📦 Пакеты ОС» showed old numbers** after a check and after an upgrade. A fresh check goes to the database
  at once, and a run makes the check again at its end.
- **The result of a relay's update was lost** when a second `update` («already at vX») ran right after it: the
  bot showed the `noop` over green steps and the audit had no `succeeded`. The bot now follows one run by its
  start time, and agent 16 keeps the verdicts of the runs before. «Уже стоит последняя версия» shows no steps
  of another deploy.
- **The English interface has no Russian parts.** The anomaly alerts on a single key, the reasons of missing
  traffic figures and the names of buttons inside the helpers' answers were in Russian there.
- **CI of a `main` commit is no longer cancelled by the next merge.** GitHub keeps one waiting run per
  concurrency group and cancels it when another arrives, even with `cancel-in-progress` off: commits merged
  within minutes got no CI result. Every `main` commit has a group of its own.

## [3.6.0](https://github.com/Egor051/vpnbot/releases/tag/v3.6.0) — 2026-12-23

### Added

- **Internal and external relays, failover from inside** («🛰 Relay» → «🧭 Роли и failover», SUPERADMIN;
  off by default — with external relays only, or every switch off, nothing changes, and the screen says
  which mode it is). A relay has a role (schema v50, `relays.location`): *internal* — in Russia, where
  the clients connect — or *external*; the migration sets what the data says (the hub → external; managed
  through the hub, 🇷🇺 in the label or named `ru…` → internal), the rest the admin chooses. docs/relay-roles.md.
  - An internal relay probes its upstreams every 30 s **by itself** (`vpn-relay-failover`, its own
    timer): a verified TLS handshake, 32 KB of HTTP over one connection, tcp 2096. After N failures in a
    row within T seconds it moves **every** forwarded port to the next live upstream — main first, then
    the external relays in the admin's order — in one nft transaction, and drops the conntrack entries
    of the dead address, TCP and UDP. It stays there while that one lives; back by «↩️ Вернуть на
    основной», or by the automatic return (off by default); a minimum interval between switches. When
    its own network is broken (`vpn-relay-netcheck`), nothing is judged and nothing switches.
  - The bot (agent 15: `failover-set`, `failover-off`, `failover-return`, `probe`) only sets it up and
    reports: a switch, no live upstream, a switch that failed, each told once and once when it is over.
  - **SOCKS5 through an internal relay**, by a DNS name of the bot's zone (`px.<zone>`): the links change
    after the port and the name are proven; one message with the new link, after the admin confirms.
  - **A second update URL** for subscriptions through the internal relay (`fallback-url` and the
    «Конфиг» screen), and **checks from Russia** every 30 minutes, made by an internal relay: both URLs,
    and at least two independent ways to the keys for every subscription, by the keys it has — one way
    only is an alert, and so is a subscription whose every relay is switched off. The bot warns before the
    URL is switched on: root on that relay can read the tokens of the subscriptions updated through it.
  - **A dead internal relay** (no other internal relay reaches it either): its names move to another
    internal relay that passes traffic, a name Cloudflare did not take is tried again; a single one is an alert. Only while the
    failover, SOCKS5 through a relay or the backup URL is on. An alert no admin received is repeated.
  - Subscription templates: the routes «внутренние relay» and «внешние relay». The subscription's
    request limit counts by token behind any relay with a role, and the budget of unknown tokens
    (`SUBSCRIPTION_HUB_MISS_PER_MINUTE`) is per relay; while it is spent every active subscription is
    still served, not only those served since the endpoint's start. The relay deploy installs `conntrack`,
    the helper and its units; `[deploy:warn conntrack_missing]` when the package did not install.
- **Subscription and key templates** («🔗 All-in-One» → «🧩 Шаблоны подписок и ключей», SUPERADMIN):
  what an all-in-one subscription holds and what the client calls its keys are templates now. The
  old basic / extended are the two built-ins (schema v49: `bundle_templates`, `key_bundles.template_id`,
  `vpn_keys.name_rand`; every subscription gets the built-in of its kind) and are served byte for byte
  as before. An admin's template: an ordered list of members (VLESS TCP / XHTTP base, multi, antisib /
  Hysteria2 × direct, one relay, or every relay «в подписках») with name templates — `{rand}`,
  `{rand:N}` (drawn once per key and stored, so the names stay between updates), `{proto}`,
  `{profile}`, `{route}`, `{relay}`, `{flag}`, `{mark}`, `{n}`, `{label}` and the admin's own
  placeholders (a value per server). Only the `#fragment` changes; the internal labels never do. A
  name is checked when the template is saved (unknown placeholder, length ≤ 64, ≤ 256 bytes
  percent-encoded), with a preview; a template holds at most 40 keys. A change of an in-use template reaches its subscriptions only
  through «применить к существующим (N)» (a plan, then each subscription atomically, TOTP
  `key_templates_apply`) or, for names and order, at their next update after a confirmation; a
  template in use is moved, not deleted. The single key types: who may issue each to themselves and
  its name. Who sees a template / a single type: every approved user or admins only; «Создать ключ»
  shows only what is offered and refuses a replayed button. The relay card's «Добавить в подписки»
  adds what each subscription's template routes through that relay. docs/key-templates.md.
- **«🔑 Добавить мой SSH-ключ»** on a relay's page and under the «no personal key» alert (TOTP
  `relay_ssh_key`): send your public key as one line and it goes into root's `authorized_keys` on
  the relay as a personal key. Agent 10's `authorized-key-add` reads the line on stdin and checks it
  again — ssh-ed25519 / ecdsa-sha2-nistp256/384/521 / ssh-rsa of 3072+ bits, no options, `ssh-keygen
  -l` accepts it, no duplicates, never a key that is there behind `command=` — and writes it
  atomically (0600, `/root/.ssh` 0700, root:root); the answer is the fingerprint. The key is kept in
  the bot's settings and pushed to every relay paired from then on; «📤 Применить ко всем relay»
  sends it to every other relay at once. A private key sent by mistake is refused and deleted from
  the chat. docs/relay.md «Adding your SSH key».
- **Scheduled reboot on relays**, offset from main's so main, the hub and the edges never reboot at
  once: the same days (5, 10, …, 30) at 01:00 UTC + `RELAY_REBOOT_OFFSET_MIN` of the relay's `.env`
  (0..360, default 30; `Persistent=false` as on main). deploy.sh installs `even-day-reboot.{timer,
  service}` on relays too, with a timer drop-in rendered from the offset (`render=reboot-offset`,
  `scripts/vpn-relay-reboot`) and an `ExecCondition=` that skips the run while an update, a
  rollback, a deploy or an SSH port migration runs; host-check expects the timer enabled and
  active. Agent 11: `reboot-offset-set` and `reboot` in `status` (the host's timers listed among
  the units); the relay card shows the slot and the next run; «🔁 Перезагрузка по расписанию» sets
  one relay's offset or puts every relay in order (30 min × its place, the hub last) — also done
  for a new relay at its pairing. docs/relay.md «Scheduled reboot».
- **Relay host plumbing on a par with main**: deploy.sh installs the journal cap
  (`journald.conf.d/10-vpn-bot.conf`, `SystemMaxUse=500M`) and the swap tuning
  (`99-swap-tuning.conf`) on relays too, and a relay-only `99-relay-forwarding.conf`
  (`net.core.netdev_max_backlog = 5000`, `net.core.default_qdisc = fq`) — of main's network
  sysctls only what acts on forwarded traffic, not the socket buffers, `somaxconn`, BBR or the
  MPTCP switch. `deploy/host/invariants.list` pins the values for role relay, so host-check
  catches drift. docs/host-state.md.
- **Cloudflare DNS from the bot**: «🔐 Сертификат и DNS» → «🌐 DNS-записи» (SUPERADMIN). The
  token's zones, a zone's records 10 a page, a record's card; add, change (name, content, TTL,
  proxy where Cloudflare allows it) and delete **A, AAAA, CNAME, TXT and MX**, every other type
  read-only. Every change is a plan first (before → after, whose the record is, what depends on
  it); «✅ Применить» (TOTP `dns_record`; the plan waits through the code, and only the plan shown
  last can be applied) re-reads the record and refuses a stale plan, writes,
  reads it back and rolls back on a mismatch, and audits `dns_record_admin_*` with the before and
  the after. The bot's own records — those the database names (`dns_records`: the domain and the
  fallback origin; `failover_names`), never a guess from a name — are marked 🤖 and changed or
  deleted only past a separate «⚠️ Это сломает …» step, which the service enforces too. Before a
  change of an A / AAAA / CNAME the plan lists what reaches the server through the name: the Xray
  and Hysteria2 addresses, the SNI, the subscription, SOCKS5, AmneziaWG, relay hosts, their agents'
  upstream and SSH. The token stays the one stored for the certificate and the fallback mode; its
  screen now lists every zone it sees and names the missing permission («Zone · DNS · Edit»).
  Cloudflare's 429 is waited out (`Retry-After`, else 1, 2, 4 s; at most 20 s a pause, 4 tries),
  its errors are shown in its own words, a network failure is a message, not a crash. docs/dns.md.
  - `DnsService` is the one API over Cloudflare (`zones` / `list_records` / `records` / `get` /
    plan → `apply` / `write_a` / `upsert_a` / `delete_a` / `remove_record`). The fallback mode, the
    IP change and the domain change now use it; the fallback mode's own Cloudflare client is gone.
- **Xray / Hysteria2 to any version**: «⬆️ Xray / Hysteria2» now has a screen per core.
  - The screen shows the latest stable release and the latest prerelease, both found in GitHub's release LIST.
    `/releases/latest` skips prereleases, and Xray marks many fresh versions so.
  - «📜 Все версии» lists every release, 30 a page, each marked ⬆️ / ⬇️ / ✅ / 🧪.
  - A downgrade and a prerelease are allowed, each with a warning in the plan.
  - A version too old for a feature the live config uses is refused: the RAW transport, REALITY's `target`,
    the XHTTP inbound and the bot's XHTTP profiles, Hysteria2's `bbrProfile` (`FEATURE_FLOORS`).
  - So is a unit that would not give the new binary `CAP_NET_BIND_SERVICE`. The shipped units grant it, so no
    `setcap` is needed.
  - The replaced binary is **kept** (`/var/lib/vpn-bot-wizard/core-archive/`; «🗄 Хранить прежних», 3 by
    default), and «↩️ vX — без скачивания» puts it back without a download, its sha256 checked.
  - verify also checks that the unit runs the NEW binary (`/proc/<MainPID>/exe`), that Xray's API answers
    (`xray api statssys`), and that the unit's journal since the restart holds no crash or failed start. A red
    item rolls back.
  - A core's update no longer replaces Xray's geodata. «🌍 Обновить geodata Xray» is its own run: v2fly's
    `geoip.dat` / `dlc.dat` with their `.sha256sum`, tested with the installed xray (`XRAY_LOCATION_ASSET`)
    before the swap.
  - An optional notice (off by default) tells the superadmins once about each new stable release of an
    installed core. A release counts as told only when at least one admin received the message.
  - Downloads, hashes and copies are streamed 1 MiB at a time: no step holds a core or a geodata file whole in
    memory. verify reads the unit's journal from before the restart, so a start that fails at once is caught.
  - Still no install-release.sh, no change to the units, and each run lives in the wizard's own unit across a
    restart of the bot. docs/core-update.md.
- **OS package updates from the bot**, main and the relays: «🧙 Мастер → 📦 Пакеты ОС» (SUPERADMIN).
  - A daily check on both roles (`vpn-pkg-check.timer`, installed by the deploy): `apt-get update` and a
    SIMULATED upgrade, split into security / kernel / other. A broken apt source (main's packagecloud
    `speedtest-cli`) is a line of its own and never fails the check. A relay's summary comes in its agent's
    `status` (agent 14).
  - A setting, off by default: notify (a set of updates told once) / by confirmation (with the buttons) /
    security installed automatically in a maintenance window (UTC). Where unattended-upgrades is enabled, the
    bot does not install security updates itself; it shows what unattended-upgrades installed and catches the
    reboot it leaves required.
  - One engine (`scripts/vpn-pkg-update`) on both roles. Before a run: the dpkg lock, `dpkg --audit`, free
    space on `/` and `/boot`, held packages left out; on a relay THE network check first (`dns` / `egress`
    refuse it, as for an update). The run is noninteractive with `--force-confold`: a changed conffile keeps
    the host's version, and the package's `.dpkg-dist` is listed in the report. needrestart's services are
    restarted, never dbus or systemd, the bot last. It runs in a unit of its own (main: the wizard mode
    `packages`; a relay: `vpn-pkg-update.service`) and is followed across the bot's restart.
  - The report: the packages installed, the conffiles kept, the restarts, `systemctl --failed`,
    `is-system-running`, and a reboot required with its reason (kernel / glibc / systemd / dbus), with
    «🔁 Безопасный ребут» on main. A new kernel whose amneziawg DKMS module is not built blocks the reboot,
    with the reason.
  - «All relays» run one at a time, with a report each; a second chain is refused. While the state of one is
    unknown (still upgrading past the limit, or unreachable), the queue waits. The scheduled reboot of main and of the relays is
    skipped while a packages upgrade runs, and while the newest kernel has no amneziawg module where it is used
    (main: the new drop-in `even-day-reboot.service.d/10-vpn-bot-guard.conf`, `ExecCondition=vpn-pkg-update
    reboot-guard`; a relay's guard asks the same engine). «Security» is only what the distribution's own
    security archive publishes. The engine reads a command's output in bounded chunks
    (its tail only, lines cut), in the wizard's runs on main too. TOTP: `wizard_packages`, `packages_relay`, `packages_settings`. docs/packages.md.

### Security

- **Pillow is no longer a dependency** (CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9, published on
  2026-12-22 with no fixed release: the dependency audit of every branch turned red, and every
  other CI job waits for it). It was there for one thing, the PNG of a connection QR code;
  `utils/qr.py` now writes that image with the standard library (1-bit greyscale, the same pixels
  as before, a smaller file). No exception was added to the audit. The bot never called the
  vulnerable function. A test keeps Pillow out of the requirements and the pinned sets.

### Fixed

- **Installing xray no longer fails on a port that is taken for a moment.** xray ended with «address
  already in use» (exit 255), systemd used up its five tries within a second and the installation — or
  a whole restore — was rolled back. An outgoing connection whose local port it is, even a closed one in
  TIME_WAIT, is enough. The installer now waits for xray's ports (up to 75 s); one that stays taken is
  named in the error together with who holds it.
- **A service that dies at its start says why.** When xray, hysteria2, SOCKS5 or nginx was not active after
  its start, the protocol installer said only that. It now adds the unit's own last words (redacted) and
  puts the unit's journal and the listening ports in the install log; the end-to-end CI jobs print them too.
- **A relay without DNS or egress is named as such, before any change.** An update on a relay
  whose hoster broke its DNS or its outbound routes went on to git fetch, tried it once and ended as
  a bare «git fetch не прошёл». Now ONE network check, `scripts/vpn-relay-netcheck` (installed on
  relays by the deploy, `OUT_OF_REPO_HELPERS`; stdlib; it never touches the host's DNS), resolves
  `github.com` and connects by IP to three independent networks at once with a 3 s timeout:
  `dns`, `egress` (more than half unreachable; it wins over dns) or `ok`. Agent 13 runs it before
  every `update` / `rollback` and refuses on `dns` («на сервере не работает DNS») or `egress` («у
  сервера нет связи с большей частью интернета — проблема у хостера») before any change; tries git
  fetch up to 3 times on a network error, as deploy.sh now does with its own fetches (a failure
  named by the same check); carries the report in `status` (`net`), shown on the relay's card. The
  new reasons are one list in deploy.sh's `DEPLOY_FAIL_REASONS`, the verdict block, the bot's
  `deploy_result` and i18n; an older agent's «Could not resolve host» reads as `dns`. The
  superadmins get ONE alert after 3 failed statuses in a row (since when, what is unreachable,
  updates refused meanwhile, «🙈 Скрыть из базовых подписок» — never done by itself) and ONE on the
  recovery, neither repeated nor lost across a restart (`schema_meta` `relay_net_alerts`). Knobs in
  the relay's `.env`: `RELAY_NETCHECK_NAME`, `RELAY_NETCHECK_TARGETS`, `RELAY_NETCHECK_TIMEOUT`.
  docs/relay.md «When the relay's network is broken».
- **A relay update cut by a dropped ssh session no longer shows ❌ while the deploy goes on.** The
  bot restarting under redeploy.sh (systemd's SIGTERM kills its ssh too), the network or the relay's
  sshd cut the session of «Обновить агент» / «Откатить релиз». The screen said «❌ SSH: —», though
  the deploy ran on in the agent's transient unit and finished. Now a cut session (ssh exit 255 with
  nothing or a session-cut line on stderr, a timeout, ssh killed by a signal) says «связь с relay
  потеряна, деплой продолжается на сервере». The bot then follows `update-status` to the deploy's
  own verdict, accepting only this run's update.json (`started_at`, `kind`). Its status, the input
  filter's confirmation and the recorded status come after a success, as before. A deploy never seen
  starting gets the ssh error; one never ending gets «итог неизвестен» after 4 h. A connection that
  never opened is still a failure at once.
  - A run is kept in `schema_meta` (`tracked_ops`, bounded). After the bot's restart it is followed
    again in the same message, or in a new one when the old one cannot be edited.
  - The bot's own stop draws nothing: no ❌, no audit, the run stays stored.
  - «⬆️ Обновить» / «↩️ Откатить» while a deploy already runs on the relay attach to it instead of
    asking to start another.
  - Exit 255 with an empty stderr reads «SSH-соединение оборвалось.» (ru/en), not «SSH: —».
  - The update and the rollback are audited once, with the real outcome (`followed: true`).
  - Agent 12: `update-status` says whether `vpn-relay-update.service` still runs (`unit`), so a unit
    killed with update.json still «running» is a failure at once.
  - The follower (services/tracked_ops.py) is one mechanism for any long operation run where the bot
    does not run.
  - docs/relay.md «When the connection drops during an update».
- **Backups: one format, one file, one channel.** A superadmin got both formats every
  `OFFSITE_BACKUP_INTERVAL`: the offsite loop (`services/offsite_backup.py`, started by `main.py`)
  sent three files (`vpnbot_backup_*.db.enc`, `vpnbot_recovery_*.tar.gz.enc`,
  `vpnbot_system_*.tar.gz.enc`) and the wizard's scheduled full backup sent
  `vpnbot_full_*.tar.gz.enc` (it logged nothing, so it was not seen in bot.log). The loop, its
  module and the panel's «💾 Бэкап БД» (which sent the three to every admin) are deleted; the full
  snapshot is the only backup and the panel's button, now «💾 Бэкап и восстановление», opens its
  screen. The snapshot (format 2) carries everything the three did: what the old system bundle
  held beyond the restorable entries (sshd, `/etc/systemd`, crontabs, UFW, fail2ban, sysctl,
  `/etc/passwd` + `/etc/group`, `/usr/local/sbin`, …) and `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` are
  **kept, never restored** — for a rebuild by hand, dropped first when the size is short. It is
  built from the INSTALLED protocols: a missing config of an installed protocol is a warning (the
  manifest, the run's log, bot.log), a removed protocol's config is skipped quietly. «♻️
  Восстановить из бэкапа» also takes each of the three old files alone and says what it restores
  (the database; `.env` and the protocols' configs; the certificate, ACME, `/etc/vpn-bot`, nginx,
  the decoy) — a partial restore that removes nothing: the recovery bundle's env file becomes
  `.env` whatever its name was (`OFFSITE_BACKUP_ENV_PATH`), its `DB_PATH` never replaces this
  host's, and `/etc/hysteria` it creates is hysteria's, as its service reads it. The kept part is
  also dropped before the snapshot's members pass the reader's 96 MiB (uncompressed), so a backup
  near the limit stays restorable. MTProxy's managed files are in the backup also when only
  `MTPROTO_MANAGED_DIR` or `MTPROTO_CONFIG_DIR` names where they are. `OFFSITE_BACKUP_INCLUDE_CONFIGS`, `_ENV_PATH`,
  `_INCLUDE_SYSTEM`, `_SYSTEM_PATHS`, `_SYSTEM_EXCLUDE`, `_SYSTEM_EXCLUDE_EXTRA`,
  `_INCLUDE_FULL` are no longer read (one deprecation warning at start). docs/backup-restore.md.
- **A relay without a personal SSH key is no longer made key-only, and its SSH port no longer
  moves** (he3, 2026-12-18: 22 → 54321 and `00-vpnrelay-keyonly.conf` while root's
  `authorized_keys` held only `command=` lines — the agent's and the jump key — a relay only the bot
  could enter). Every path that turns key-only on or moves the port now asks first whether root has
  a key without `command=` (`vpn-bot-ssh-port personal-keys`): deploy.sh gates the drop-in
  (`gate=PERSONAL_KEY`) and prints `[deploy:warn no_personal_key]`; the migration plan becomes
  `keyless` (`begin`/`confirm-session` refuse, a cancel still works); agent 9 refuses `ssh-port-set`
  to a new port and `ssh-port-finish` (`no_personal_key`); the host check judges the drop-in only
  with a key and WARNs about the held-back move; `install.sh --relay` ends with a framed warning.
  `status` carries `personal_keys`; the relay card shows it, with a bold warning at 0, and the
  superadmins are told once per relay and pairing. docs/relay.md «No personal key, no key-only».
- **The scheduled reboot runs at 01:00 UTC whatever the server's time zone.**
  `even-day-reboot.timer`'s `OnCalendar=` had no zone, so systemd read 01:00 in the host's own zone:
  a server set to Moscow time rebooted at 22:00 UTC the day before, not at 01:00 UTC (04:00 MSK) as
  the timer, the docs and the bot say. The calendar now names `UTC`. The next deploy installs the
  changed unit and runs `daemon-reload`, after which systemd uses the new calendar; a host already
  in UTC reboots at the same time as before.

## [3.5.1](https://github.com/Egor051/vpnbot/releases/tag/v3.5.1) — 2026-12-16

### Fixed

- **A slow deploy is no longer reported as failed** (he2, 2026-12-16: «Обновление relay не встало …
  деплой не закончился за отведённое время» at test 7909 of 8167, while the deploy went on in its
  own unit and finished). The relay agent's `update` / `rollback` waited at most 2580 s for
  `redeploy.sh` and the bot's ssh call 2760 s; «⬆️ Обновить бота» gave plan (`CHECK=1`, the whole
  suite) 3600 s and apply 5400 s. On a 1 vCPU host Phase 1 alone now runs over 40 minutes and
  grows with the suite, and killing the waiter never stopped the deploy — it only produced a false
  failure. These waits have **no total limit** now (`scripts/vpn-relay-agent`, `vpn-relay-update`
  unit, `services/relays.py` `AGENT_UPDATE_TIMEOUT = None`, wizard `MODES["update"]` plan/apply
  `None`); a **hung** deploy is told by its silence instead: no output for 30 minutes
  (`UPDATE_QUIET_LIMIT` / `DEPLOY_QUIET_LIMIT`; pytest prints a character per test, each test has
  its own 120 s limit) ends the wait with the new reason `stalled` («деплой слишком долго ничего
  не выводил — похоже, завис; ожидание прервано, сам деплой не остановлен»), its step and its last
  lines. A dead ssh connection still ends the bot's call through `ServerAlive*`. What the waiters
  keep of the output is bounded (64 KiB head + 2 MiB tail). The wait's own line no longer sticks to
  pytest's last dots («.....bash: timeout after 2580s»). A relay updates under the agent it
  already has: the update that brings this one may still stop at the old limit once.

## [3.5.0](https://github.com/Egor051/vpnbot/releases/tag/v3.5.0) — 2026-12-16

### Added

- **Moderators get their own command menu** (audit Z02-024). Granting the role publishes the moderator
  commands to that chat (`BotCommandScopeChat`, ru and en); taking it away, or blocking the user, removes
  them. At start the bot publishes them to every current moderator in pages of 50, pausing between chats
  and waiting out one flood limit (`bot/commands.py`); a failure is logged, never fatal.
- **Observer mode: apply a new WARP config from the bot** (audit Z11-033). With systemd owning the
  tunnel, a new config is written but `awg-quick@out-warp` keeps the old one until it restarts, so
  the bot now says «Config saved» and why, not «installed». When the bot runs as root (the default)
  the message carries «🔁 Apply the config (restart the tunnel)»: confirmation and TOTP, then
  `systemctl restart awg-quick@out-warp.service` (the routes and the split follow it, `PartOf=`) and
  an immediate `warp-routes-reassert.service` for the hysteria fwmark rule. In the sudo helper mode
  the message names the command instead (no new sudoers grant).
- **`warp-failsafe.timer`** (audit Z11-030): the boot failsafe runs from a timer, 75 s after the
  boot, as a oneshot without `sleep`; installed and enabled by the deploy wherever
  `warp-routes.service` is, and the service's old `multi-user.target.wants` link is retired.
- `tests/test_warp_table_parity.py`: every script that routes through table T reads it from
  `awg show <iface> fwmark`; the `MARK=…; TABLE=51820; HYUID=992` fallback line is pinned against the
  uninstaller's own parser and the installer's preferred uid.
- **The deploy installs every repo unit, drop-in and helper the host runs** (`scripts/deploy.sh`,
  `MANAGED_HOST_FILES` / `OUT_OF_REPO_HELPERS`). New entries: `vpn-bot-subscription.service`
  (`gate=SUBSCRIPTION;enable=new`: installed while `SUBSCRIPTION_ENABLED=true` and started the first
  time — a start that fails is disabled again with a WARNING), the ip2asn service and timer (once the
  timer is installed), the WARP units — `warp-routes`, the reassert service and timer,
  `warp-failsafe`, `vpn-bot-warp-split` and the MTProxy ordering drop-in — once `warp-routes.service`
  is installed, `vpnbot-hy2-warp-mark.service` once its helper is, the Hysteria restart drop-in
  `10-vpnbot-restart.conf` (`Restart=on-failure`, for `hysteria-server.service` and the
  `hysteria-server@.service` template, upstream units untouched, Z08-022), the five
  `deploy/helpers/*` backends of the helper-nonroot mode (Z08-023) and the managed-MTProto wrapper
  `run-mtproxy-managed` (0700; `mtproxy` restarted when it was running). A feature that is off gets
  nothing installed or enabled (docs/host-state.md, «Units of optional features»). Every file is
  installed atomically (a temp file in the same directory, then `mv`), a changed unit that was
  active is restarted (the sidecar wait, as before), the files are in the backup and restored on a
  rollback, which also restarts again whatever the deploy restarted. Phase 1 prints
  `would install/update: <path> (<short diff>)`. The unit drift gate now covers only units outside
  the registry.
- **Per-service environment files** (`deploy/service-env.py`, `deploy/service-env/*.keys`). The
  subscription endpoint, `vpnbot-hy2-auth` and the ip2asn refresh read
  `/etc/vpn-bot/env/<service>.env` (root:vpn-bot 0640, written atomically by the deploy) holding only
  the keys of their allowlist in the repo — never `BOT_TOKEN`; `tests/test_service_env.py` fails when
  the code reads a key its allowlist lacks. Phase 1 names the keys that would change, never a value.
- **`vpn-bot-host-check` warns about `/proc` without `hidepid=2`** while MTProto is on: the MTProxy
  client secrets are `mtproto-proxy` arguments (Z04-040).

- **CI fails a change that makes deploy Phase 1's pytest outgrow the production host** (CI only). The
  `tests-host-like` job runs the suite exactly as `scripts/deploy.sh` Phase 1 does (one process,
  `python -m pytest -q -p no:cacheprovider`, from a detached worktree) under `scripts/pytest_rss_gate.py`,
  which reads the run's peak RSS (`getrusage(RUSAGE_CHILDREN)`, GNU time's «Maximum resident set size»)
  and fails over `PYTEST_RSS_BUDGET_MB` = 550 MB, kept in the Makefile only; `make test-rss` is the same
  check locally. The 2026-12-04 case, brought back in CI: with the `MAX_NODEID_LEN` guard of
  `tests/conftest.py` on, collection stops at once on the 80 MB node id (peak 539.7 MB, under the budget:
  the guard is what stops it); with the guard off, as on 2026-12-04, the whole run goes through and peaks
  at 9575.8 MB — red.
- **CLAUDE.md and AGENTS.md**: the target hardware (1 vCPU, ~1 GB RAM + 2 GB swap, the suite run as root
  next to production), the memory rules for runtime code and for tests, the budget and how to measure it.
  CONTRIBUTING.md points there.
- **deploy.sh Phase 1 runs pytest in a cgroup of its own with a memory limit.** Each pytest of the gate
  (the collection, the full run, the re-run) runs in a transient systemd scope with `MemoryMax=640M`,
  `MemorySwapMax=512M` (knobs `PHASE1_TEST_MEMORY_MAX` / `PHASE1_TEST_SWAP_MAX`, forwarded by
  `redeploy.sh`), `OOMPolicy=continue`, bound to the deploy unit, at `oom_score_adj` 1000. A test that
  eats the host's memory is killed alone by the kernel; deploy.sh lives on and stops Phase 1 with the new
  reason `tests_oom` — no flaky re-run, the test that was running («тест N из M», its node id), the limit
  and the peak, which the bot shows. Without systemd-run, cgroup v2, the memory controller or swap
  accounting the tests run as before and `[deploy:warn tests_unlimited]` says why. On 2026-12-04 a test
  grew pytest to 2160 MB and the kernel's global OOM killer could have taken the bot or xray.
  ([docs/deployment.md](docs/deployment.md#the-memory-limit-of-the-phase-1-tests))
- **CI lints, type-checks and shellchecks what runs as root.** The 32 root helpers written in Python have
  no `.py` extension, so `ruff check .` and mypy never reached them; they are listed in `[tool.ruff]
  extend-include` (ruff, and so deploy.sh Phase 1) and checked by `make typecheck-scripts`. `make shellcheck`
  covers the bash scripts. CI calls `make typecheck` instead of restating the mypy paths, and
  `tests/test_repo_metafiles.py` pins the helper list, the gates and the coverage floors to one source.
  (audit Z12-001, Z12-009, Z12-026, Z12-034, Z12-041)
- **Retention of old broadcast deliveries and relay pairings** (audit Z01-024). Once a day the key-expiry
  job deletes the per-recipient rows (`announcement_deliveries`) of broadcasts that finished (completed,
  cancelled) more than 90 days ago — the batch and its totals stay — and `relay_pairings` in a final
  state (completed, cancelled, expired) older than 30 days. A failed broadcast (resumable by «Повторить»),
  pending, sending and scheduled broadcasts,
  pending pairings and every request table are untouched. Batches of 500 rows, each its own short
  transaction; no VACUUM; no new background loop.
- **The proxy panel shows the format of `MTPROTO_SECRET`** («static secret: 32 hex / with the dd prefix /
  fake-TLS (ee) / in no known format»), never the secret; deploy Phase 1 prints the same class (Z04-039).
- **Deploy Phase 1 checks two `.env` values before any change** (`settings_env_phase1`): the format of
  `MTPROTO_SECRET` (through the checkout's own `utils/mtproto_secret.py`, the secret on stdin — a WARNING
  for an unknown format, never fatal) and `SUBSCRIPTION_PUBLIC_PORT` equal to `SUBSCRIPTION_BIND_PORT` with
  the subscription on, which vpn-bot-subscription cannot start with — refused, nothing changed.

### Changed

- **The project's own domain is gone from the docs, tests and examples** (audit Z12-044): `*.example.net`
  names and a `/var/www/decoy` docroot instead; the uninstall's list of what it keeps says «the decoy site
  under /var/www» (its deny-list already covered all of `/var/www`). Git history is not rewritten.
- **docs/operations.md, the IP-to-ASN table**: an IPv6 client counts as its `/64`, the download is HTTPS
  only with redirects included, and `IP2ASN_MAX_BYTES` (200 MiB) caps the download and the table.
- **The first setup points the domain at main's public address** (audit Z05-006). The A record takes
  what the address drift check would store first (`IpChangeService.public_ipv4`): `XRAY_PUBLIC_HOST` /
  `HYSTERIA2_HOST` when an IPv4, else the address the internet sees; the interface address only when
  neither is known, so a host behind 1:1 NAT no longer gets its private address and still gets a record
  when nothing public is known (the case revert 58136b3 kept). The setup e2e mocks the public address
  instead of reading the runner's interface. ([docs/first-setup.md](docs/first-setup.md))
- **A rejected access request waits 24 hours** (audit Z02-022). During the cooldown `/start` answers with
  the time left and the admins are not notified again.
- **The global superadmin-claim limit is 200 attempts an hour** (was 20; audit Z02-021): twenty throwaway
  accounts no longer lock the operator out. The per-account limit is unchanged.
- **The server-status network chart has one shared sampler** (audit Z04-035). The sampler closes a column
  every three ticks into a bounded ring buffer; opening or redrawing the panel only reads it.
- **Times on the dashboard and the server status carry their zone** («обновлено 12:34:56 МСК»; audit
  044), in the bot's display zone.
- **The broadcast card is translated** and the hysteria2 config card title follows the user's language.
- **Special-purpose ranges in the WARP split list are filtered** (audit Z11-031). `0.0.0.0/8`,
  `100.64.0.0/10`, `192.168.0.0/16`, `198.18.0.0/15` and `240.0.0.0/4` are left out of whatever is
  applied — feeds, approvals, manual changes, «🔄 Apply» — with a WARNING, a count and a sample in
  the bot, and the entries in the audit row; a new manual entry in one is refused. The guards still
  see the whole list first, the cap counts only what is written, and a list made of nothing else is
  refused rather than written empty.
- **A new split list is applied in place** (audit Z11-034). `vpn-bot-warp-split-apply` asks for
  `systemctl reload-or-restart` and the unit has `ExecReload=… apply`: a restart ran
  `ExecStop=revert` first, a full-tunnel window on every list change. The apply is make-before-break:
  the wanted routes go in first, the table default and the stale prefixes leave after, so a failing
  add leaves the table as it was.
- `vpnbot-hy2-warp-mark` reads table T from the WARP interface's fwmark and the hysteria uid by name
  at run time; `TABLE=51820` / `HYUID=992` stay only as fallbacks (audit Z11-032). The protocol
  installer no longer blocks Hysteria2 on a WARP host when uid 992 is taken. Its unit header now says
  the helper installs the `fwmark lookup T` rule itself (Z11-028).
- `even-day-reboot.timer`: `Persistent=false` — a run missed while the host was off is skipped, not
  made up right after the boot (audit Z07-017; the name stays, the docs give the schedule).
- The comments of `deploy/host/` are in English (audit Z07-018); a test keeps them so. An ssh-class
  host file whose copy differs only in comment lines is reinstalled without `ALLOW_SSH_CHANGE`, still
  followed by `sshd -t`, the reload and the listening check.
- **Sudoers audit: `NOPASSWD: ALL` is fatal only for the project's service accounts** (Z08-021).
  `check_sudoers_dir` stops the deploy when such a grant reaches `vpn-bot`, `hysteria`, `mtproxy` or
  the bot unit's `User=` (by name, group, `ALL` or a `User_Alias`); for any other account it is a
  WARNING and the deploy goes on.
- **`claim.json` belongs to the account the bot runs as** (`scripts/install.sh`): `User=`/`Group=` of
  `vpn-bot.service` (root by default), set with `chown -h`; a symlinked `/etc/vpn-bot` is refused.
- **deploy.sh and `vpn-bot-host-check` read booleans like the settings do** (`y` counts as true;
  `tests/test_bool_parity.py`), and the WARP data-plane check derives its client subnet from
  `AWG_NETWORK`.
- **Docs**: the README's no-wrapper fallback writes `deploy.sh` to a root-only `mktemp` file instead of
  `/tmp/deploy.sh`; the unpinned `pip install --upgrade pip` is gone from the install outline; the
  manual install steps for the units above are replaced by what the deploy does.
- **`redeploy.sh` refuses the read-only modes it used to drop, and a second deploy.** `PHASE1_ONLY=1` or
  `ROLLBACK_LIST=1` on its command line was dropped silently and a full deploy of production ran; both are
  refused now with the read-only route (`CHECK=1`, `sudo ROLLBACK_LIST=1 bash scripts/deploy.sh`). While
  `vpn-bot-deploy.service` is active it refuses before writing anything. (audit Z08-007, Z08-008)
- **WARP tunnel and split-list texts follow the bot's language.** The tunnel errors and admin alerts were
  fixed Russian strings, the split-list guard reasons and refusals fixed English ones; they now come from
  ru/en i18n keys, rendered in the active locale. (audit Z11-027)
- **`docs/warp*.md` describe the routing as it is**: the client subnet taken from `awg0`, the reassert gate,
  make-before-break apply, the refused config keys, public-only feeds, the limits; the Russian page gets
  the reassert timer / networkd drop-in section. (audit Z11-028)
- **README, README_RU and CONTRIBUTING match the code**: hashed installs, `make` targets instead of
  spelled-out commands (the mypy one skipped `subscription_server/`), an empty `ADMIN_IDS` allowed, the
  layout, all 31 tables, every guide, the Russian deploy section, the 15 names `redeploy.sh` forwards, the
  runtime licenses. `tests/test_documentation_content.py` checks each list against its source. (audit
  Z12-010, Z12-011, Z12-012, Z12-013, Z12-014, Z12-015, Z12-016, Z12-017, Z12-037, Z12-040)
- **SECURITY.md supports the latest release and `main`** and names a reporting route that works while
  GitHub's private reporting is off; the issue/PR templates offer relays, the subscription endpoint, the
  wizard and CI; the code of conduct gives a contact procedure. (audit Z12-018, Z12-019, Z12-020, Z12-038)
- **`MTPROTO_SECRET` is normalised** (Z04-039, option a): 32 hex digits, `dd` + the key, an `ee` fake-TLS
  secret or the base64 of any of them. The `dd` prefix is taken off (option 2 adds it back), a fake-TLS secret
  gives one link (it has no `dd` variant). A value in no known format turns the static links off with a
  WARNING (`err_mtproto_not_configured` on issue) — the bot still starts. Static accesses stored with a `dd`
  prefix show the fixed links without a migration; managed secrets are never rewritten.
- **In `XRAY_APPLY_MODE=api` a shortId change goes through `rmi` + `adi`** (Z03-007, option b): a key's new
  or removed shortId (`XRAY_MANAGE_SHORT_IDS`) and `ensure_short_id` rebuild the inbound through the API like
  a client add/remove, instead of a `systemctl reload` of the whole Xray. That reload never worked with the
  shipped unit (`deploy/xray/xray.service` has no `ExecReload=`): the change was rolled back and the key
  issue failed. If the API step fails, config.json and the inbound are put back from the backup and the same
  change is applied through the existing `systemctl restart` path, with a WARNING in the log; a candidate
  that fails `xray -test` still stops the operation.
- **`IP_DRIFT_CHECK_INTERVAL` has a floor of 60 s**: 1–59 is raised to 60 with a WARNING (`0` still turns
  the check off); each check asks Cloudflare's `/cdn-cgi/trace`.
- **One source for the AWG MTU range**: `AWG_MTU_MIN` / `AWG_MTU_MAX` (config/settings.py) bound `AWG_MTU`, a
  key's own MTU, the admin's and the user's MTU prompts and their texts (`{min}`–`{max}`).
- **`IP2ASN_DB_PATH` is a setting** (`Settings.ip2asn_db_path`, default `/opt/vpn-service/data/ip2asn-v4.tsv`)
  the bot hands to `adapters/ip_asn.py` at start; a value with control characters falls back to the default
  with a WARNING.
- **The spiderX pool reaches the database from Settings** (Z01-022, option A): `Database(...,
  spider_x_pool=...)` from `init_db.py` and `bot/app.py`; without it the environment is read as before (the
  test wrapper only — see the TODO in `db/database.py`).
- **The key-expiry job walks expired keys by keyset** (`list_expired_active_page`): each page starts after
  the last row of the one before; a run logs one traceback for the first failed revoke and a line for each
  later one, then the run's count (hundreds of tracebacks cost seconds of CPU on a 1-vCPU host).

### Security

- **Unknown subscription tokens through a hub have one budget** (audit Z10-013). Through a hub the limit
  is per token, so tokens that resolve to nothing were not limited at all. `SUBSCRIPTION_HUB_MISS_PER_MINUTE`
  (default 60, `0` = off) such misses a minute through all hubs together; beyond it a token the endpoint
  has not served since its start gets `429` before it is looked up, and a served token keeps working.
  ([docs/subscription.md](docs/subscription.md#fail-closed-behaviour))
- **New WARP split feeds must be `https://`** (audit Z11-035): a plain-http feed can be rewritten on
  the path. A source stored before the rule keeps working, with a WARNING on every refresh and ⚠️ in
  the sources panel.
- **`vpn-bot-awg-apply` takes a key allowlist, not a hook blocklist.** The root helper accepted any key
  the hook policy did not name, so a candidate could carry `SaveConfig` or a hook spelled in a way awg-quick
  still reads. Now every `[Interface]`/`[Peer]` key must be one the bot's generator writes (AWG `Jc`…`I5`
  included). The same structural rules apply: one `[Interface]`, nothing before the first section, no
  unknown section, no line without `=`, no NUL. Anything else is refused (exit 64) and nothing is applied.
  `check-live` (root-only) checks the live config against the same rule. `vpn-bot-warp-install` and the
  bot's WARP validator use the same allowlist. `vpn-bot-warp-iface` refuses a config that is not root's
  own regular file or that carries a hook, before `awg-quick up`/`down`. (audit Z08)
- **deploy.sh no longer chowns the shared WAL database by itself.** `fix_db_perms` ran `chown`/`chmod` as
  root, without `-h` and without a symlink check, in a directory `vpn-bot` owns. It now calls
  `vpn-bot-db-perms`, which refuses a symlink, uses `chown -h` and runs `chmod` through `setpriv`. A
  refusal stops the step safely and leaves the target untouched. (audit Z08)
- **Every root helper runs with an absolute interpreter and `-I`.** The bash helpers moved from
  `#!/usr/bin/env bash` to `#!/bin/bash`; `deploy/backend-config-sync.py` and
  `deploy/check-nonroot-helper-mode.py` (and deploy.sh's own calls of them) to `/usr/bin/python3 -I`. A
  parity test pins the shebang of every file installed as a root helper. (audit Z08)
- **MTProxy never runs as root.** `run-mtproxy-managed` and the settings refuse root (UID 0 under any
  name) in every mode. An empty `MTPROTO_RUN_USER`/`MTPROTO_RUN_GROUP`, or a root value, is replaced by
  the dedicated `mtproxy` system account with a WARNING, so `.env` needs no edit. deploy.sh creates that
  account idempotently when MTProxy is on and removes it on rollback if it made it. Phase 1 prints which
  account mtproxy will run as. (audit Z04/Z08)
- **helper-nonroot restores only snapshots root made itself.** `vpn-bot-wizard-backup` keeps a copy of
  each snapshot in a root-only 0700 store, with its sha256 in a root-owned manifest. `vpn-bot-wizard-restore`
  takes the snapshot by its digest from that store and checks the sha256. An upload the bot's user wrote is
  refused unless root owns the file and its directory. (audit Z05-008)
- **The relay pairing token is no longer in ssh's argv on the main server.** Agent v8 reads the token of a
  bare `hello` from stdin, and every answer, a refusal included, carries the agent's version. The bot learns
  the version from its host-key probe, which carries no secret, and sends the token on stdin to agent ≥ 8.
  An older agent still gets `hello <token>`, with a WARNING. That path is deprecated and goes once every
  agent is ≥ 8. ([docs/relay.md](docs/relay.md)) (audit Z09-008)
- **Nothing runs under `python -O` / `PYTHONOPTIMIZE`.** `main.py`, `init_db.py`, `python -m
  subscription_server` and `python -m hy2_auth` refuse to start under it (exit 78) because `-O` strips their
  asserts. Phase 1 of deploy.sh refuses a `PYTHONOPTIMIZE` in `.env` before it changes anything. A test
  keeps every runtime `assert` to an invariant (`is not None`, `isinstance`), so untrusted input is always
  checked by an explicit raise. (audit Z12-035)
- **The SSH port and UFW confirm buttons work in a private chat only.** «Подтвердить» of an SSH port
  migration (main and relay) and of the UFW dead-man went straight to the superadmin check and the TOTP
  gate, whose code is typed in the chat of the button: pressed from a group (a forwarded message keeps
  its buttons) the code would be typed there. They now refuse anything but a private chat. (audit Z07-006)
- **The SSH port proof no longer reads the whole sshd journal.** `journalctl -u ssh.service --since
  <phase 1>` had no `-n`: a phase 1 waiting for days next to a brute force on the old port could pull
  hundreds of MB into the helper on a 1 GB host at every plan, advance and dead-man check. It reads the
  newest 20000 entries now. (audit Z07-001)
- **The AWG helper refuses a candidate that changes the `[Interface]` hooks.** In the helper-nonroot model
  a compromised bot could put a `PostUp` command into its candidate, and `awg-quick` runs it as root on the
  next start. The candidate's PreUp/PostUp/PreDown/PostDown/SaveConfig lines must equal the live config's
  (parsed as awg-quick parses them); a NUL byte is refused. (audit Z08-001)
- **The apply helpers check and install the same bytes, one apply at a time, every command bounded.** The
  xray, AWG and MTProxy helpers re-opened the bot-owned candidate for each check and for the install, so a
  rewrite in between installed what was never checked, and a FIFO hung the root helper. They read it once
  (no symlink, a regular file, capped) into a root-private copy, hold a lock per apply, put a timeout on
  every command; `vpn-bot-socks5-user set-password` caps its input. (audit Z08-002, Z08-005)
- **The MTProxy helper checks env values like the managed wrapper.** Run user and group must be names and
  not root (uid/gid 0), ports and workers ASCII numbers in range, no control characters anywhere: an
  `MTPROTO_RUN_USER=root` config is refused now. (audit Z08-004)
- **Deploy and redeploy supply chain.** deploy.sh installs the production venv with
  `pip install --require-hashes -r constraints-hashed.txt`, like `install.sh` and Phase 1 (an older tree
  without that file falls back with a warning); redeploy.sh writes deploy.sh to the root-only
  `/run/vpn-bot-redeploy/deploy.sh` by rename, not to `/tmp/deploy.sh` in place. (audit Z08-007, Z08-009)
- **The non-root setup cannot lock everyone out of sudo, and its check tells the truth.**
  `setup-nonroot-helper-mode.sh` checks the sudoers copy with visudo under an inert name, then renames it,
  and runs from any directory; `check-nonroot-helper-mode.py` finds `NOPASSWD:ALL`-style grants however
  spaced and, as root, asks `sudo -l -U vpn-bot`; the Python root helpers run under `/usr/bin/python3 -I`.
  (audit Z08-011, Z08-015, Z08-016)

- **A relay's public host and its forward target can no longer be a non-public address.** The public host
  for links accepted 127.0.0.1, private, CGNAT and link-local IPv4 (169.254.169.254 included): every key
  pointed there and the health loop probed it from the main server each pass. It is now refused like the
  relay's SSH address; `vpn-relay-apply` also refuses a link-local `RELAY_UPSTREAM_IPV4` or A record of
  `RELAY_UPSTREAM_HOST` as its DNAT target. (`services/relays.py`, `scripts/vpn-relay-apply`; audit
  Z09-003, Z09-009)

- **The subscription endpoint rate-limits an IPv6 client by its /64.** The bucket of `GET /sub` and
  `POST /relay/ssh-probe` was the full peer address, and an IPv6 host picks any source in its /64: every
  request got a fresh bucket and pushed real clients out of the limiter's LRU table. A client is now its
  IPv4 address or its IPv6 /64 (an IPv4-mapped peer counts as IPv4). (audit Z10-001)
- **The subscription endpoint closes an idle connection after 15 s.** Its runner kept aiohttp's default
  keep-alive of 3630 s, armed at accept: a client sending nothing, or a header byte at a time, held a
  connection of the public TLS port for an hour, enough of them to exhaust the 1 GB host. (audit Z10-002)
- **The read-only `vpn.db` URI is percent-encoded.** hy2_auth and the subscription endpoint opened
  `file:{path}?mode=ro`: a `?` in `DB_PATH` dropped `mode=ro` (a read-write connection and a stray empty
  file), a `#` cut the path, a `%3F` opened another file. Both use `hy2_auth.store.readonly_uri()`, the
  absolute path percent-encoded behind `file://`. (audit Z10-005)
- **A Hysteria2 handshake no longer reads every active key.** Each one ran a full SELECT, a `json.loads` per
  row and an early-return compare loop: on 1 vCPU unauthenticated handshakes cost O(keys) each and their
  timing told the key count. hy2_auth keeps a SHA-256 index of the secrets, rebuilt only when `PRAGMA
  data_version` shows a commit (a revoke still applies on the next handshake). (audit Z10-007)
- **The subscription endpoint gives every other path or method the same empty 404, with no `Server`
  header.** aiohttp's "404: Not Found", a 405 with `Allow` and `Server: Python/3.12 aiohttp/3.14.5`
  mapped the endpoint and named exact versions; only a request too malformed to route still gets the
  parser's 400. (audit Z10-010)
- **One subscription counts under at most 4 host names a day.** Any valid token sent with 16 junk `Host`
  headers took all the day's host slots of «🌐 Смена домена», so the old domain read as unused and the
  domain change could be finished too early. (`subscription_server/hosts.py`; audit Z10-014)
- **The hy2_auth unit backs off its restarts and talks to loopback only.** It restarted every 5 s for ever;
  now 5 s to 60 s in 4 steps (`RestartSteps`, `RestartMaxDelaySec`), and `IPAddressDeny=any` with
  `IPAddressAllow=localhost` (its peers are hysteria-server and the bot's probe). deploy.sh installs the
  unit as before. (`deploy/vpnbot-hy2-auth.service`; audit Z10-015)
- **An uploaded WARP config can no longer smuggle in a root hook.** The bot and the root install helper
  matched `PreUp/PostUp/PreDown/PostDown` with a regex that `Post\0Up` or `\vPostUp` slipped past, while
  awg-quick, which runs hooks as root, reads them as `PostUp`. Keys are now read the way awg-quick reads
  them; control characters and non-ASCII keys are refused. (audit Z11-001)
- **Prefix feeds are fetched from public addresses only.** A feed URL, or a redirect from it, could make
  the bot request loopback, private or link-local services (hy2-auth, the stats API, cloud metadata).
  Every hop's address and scheme is checked; redirects are followed by hand. (audit Z11-006)
- **Root WARP helpers run their Python with `-I` and bound their input.** The install helper reads a
  regular file of at most 64 KiB directly in `/run/vpn-bot/warp` without following links; the split-apply
  helper reads at most 4 MiB and 100 000 strict IPv4 prefixes, never `/0`. (audit Z11-008, Z11-013,
  Z11-016)
- **A WARP config pasted as text is deleted from the chat** like an uploaded one: it carries the tunnel's
  PrivateKey. (audit Z11-020)
- **The dev/test set has no known vulnerabilities and is audited.** It is installed as root into Phase 1's
  test venv on the production host and carried 44 advisories (filelock, urllib3, msgpack, setuptools);
  they move to patched versions and `make audit-dev` runs in CI. (audit Z12-003, Z12-023)
- **CI keeps no token after checkout, and the release workflow publishes only a version tag.** Checkouts
  pass `persist-credentials: false`; the unhashed pip upgrade is gone; a push to `main` no longer cancels
  the previous main run; `release-installer.yml` refuses anything but `vMAJOR.MINOR.PATCH` (the stray
  `v.3.1.0` would have become what `install.sh` installs) and checks out `refs/tags/<tag>`. (audit
  Z12-005, Z12-006, Z12-007, Z12-008)
- **`make lint` installs ruff by hash and never deletes a directory that is not its venv**: `make lint
  LINT_VENV=bot` deleted `bot/`. (audit Z12-004, Z12-025)
- **The tests' network guard covers reverse DNS, the system's network clients and the whole session.**
  `gethostbyaddr`/`getnameinfo`, starting the system's ssh/ping/curl, and anything at collection, in a
  module fixture or a leftover thread could reach the network from the deploy host unseen. (audit Z12-027)

### Fixed

- **The protocol installer's log is redacted as the bot redacts** (Z05). Its redaction table was an old
  copy of `utils/redact.py`: a secret named with a prefix or quoted (`api_key=`, `"secret": "…"`), a
  bare credential in a URL (`vless://<uuid>@`), a padded URL-safe key and a subscription path were not
  masked in `/var/log/vpn-bot-protocol-install.log`. It now holds every pattern of the bot's, pinned by a
  parity test.
- **Tests**: the root helpers' hardcoded names (`LOGIN_PREFIX` of `vpn-bot-socks5-user`, `TARGET_DIR` and
  `SERVICE_NAME` of `vpn-bot-mtproxy-apply`) are pinned to the bot's defaults and `.env.example`; the
  requirements pin parser reads `name[extras]==version` (such a line was skipped whole); the maintenance
  banner test no longer puts 3500 characters into its node id.
- **A trial AmneziaWG key arrives as a real `.conf`** (Z02). The file held the HTML key card; the card is
  now its own message and the file is the client config the generator wrote.
- **A broadcast to a user who blocked the bot counts as skipped** (audit Z02-023): «Повторить» does not
  try them again and the card shows them apart («заблокировали бота»).
- **IDN domains (`.рф`, punycode TLDs) pass the wizard, the first setup and the protocol installer**, as
  they already passed the certificate helper: one pattern in `utils/dns_names.py`, mirrored by the
  helpers and pinned by a parity test.
- **`hosts.json` of the subscription endpoint stays within the size the bot reads** (4 MiB,
  `utils/hosts_file.py`): the writer drops the oldest day first and never writes more; a larger file is
  refused whole, not cut into invalid JSON.
- **The server-status «detailed» toggle carries its target state**, so a double tap does not flip it back
  (audit 036).
- **Shutdown waits for the auto-refresh tasks** (5 s at most) instead of only cancelling them (audit 043).
- **QR rendering and the MTProxy file writes run off the event loop** (Z02, Z04).
- **The domain-change screens answer the button first** (audit Z06-017), then draw.
- **A WARP split alert that Telegram cannot parse as HTML is resent as plain text** (Z11 → Z02).
- **The health server no longer writes an access-log line per probe** (Z10 → Z02).
- **Links to the fallback mode point at `docs/relay.md#fallback-mode-hub`** (Z09 → Z02).
- `warp-routes-reassert.service` puts back the hysteria fwmark rule too (`ExecStartPost=` re-runs
  `vpnbot-hy2-warp-mark apply` while its unit is active): awg-quick's teardown deletes every rule
  that points at table T, the hysteria one included (audit Z11-026).
- `XRAY_APPLY_MODE=api`: a client write that also changes the WARP `sendThrough` of the freedom
  outbound is applied by a restart of Xray. The API path re-creates only the inbound, so the new
  egress address sat in config.json while the running outbound kept the old one; a reload does not
  rebuild an outbound either. A write that does not change it keeps the API path.
- **`vpn-bot-subscription.service` named the old `vpn-bot-hy2-auth` unit** in its comments and now
  reads only its own environment file; shellcheck findings SC2015 (`scripts/install.sh`) and
  SC2012/SC2016 (`tests/e2e/run_relay_install_e2e.sh`) are fixed.
- **A deploy killed for memory no longer reads «Шаг деплоя: неизвестен».** `redeploy.sh` and the relay
  agent's transient units start with `-p OOMPolicy=continue`, so an OOM kill of one process no longer
  makes systemd stop the deploy unit with deploy.sh in it; and when a deploy still ends without a result
  line, «⬆️ Обновить бота» and «⬆️ Обновить агент» ask systemd (`systemctl show`, the unit's journal) and
  the bot says «деплой убит нехваткой памяти (OOM)» (`oom_killed`).
- **CI: the first-setup and restore jobs no longer pass or fail by the runner they land on.** Some
  GitHub-hosted runners run their own `egress-outbound-proxy.service` on 127.0.0.2:443, and xray's
  0.0.0.0:443 cannot be bound beside it: the install rightly stopped at `xray_start` (run
  51145339273). Before root's network is closed, both jobs now send the runner's names to its direct
  resolver, stop that one unit, and check that port 443 is free and that GitHub is still reached
  (`tests/e2e/runner_proxy.sh`); if not, everything is put back and the job says so. A runner without
  the unit gets a stand-in at the same address, so every run takes the same path. The installer is
  unchanged: on a server a taken 443 still stops the install, whoever holds it.
- **CI: the rollback drill no longer passes or fails by the runner it lands on.** Some GitHub-hosted
  runners carry `/etc/systemd/resolved.conf.d/90-egress-proxy.conf` from their own egress-proxy setup;
  its `DNS=` beats the repo's `10-vpn-bot.conf`, so Phase 1 rightly stopped on «BEATEN resolved
  Resolve.DNS» and the drill failed on those runners only (run 48310800965). The drill now puts that one
  file aside before it starts, restarts systemd-resolved, checks that pip's index and deploy.sh's probe
  host still resolve, and puts it back at exit (`tests/e2e/runner_resolved.sh`); the job gives a runner
  without it the same file, so every run takes the same path. The host check is unchanged: on a server
  this or any other drop-in that beats `10-vpn-bot.conf` still stops the deploy, and on the runner any
  other drop-in still fails the drill.
- **A «Подтвердить» pressed while the deploy finishes an SSH port migration no longer undoes it.** Every
  read-modify-write of `/var/lib/vpn-bot/ssh-migration.json` runs under
  `/run/vpn-bot-ssh-migration.lock` (taken after the deploy's lock) and reads the state again under it;
  a migration finished meanwhile is reported as already finished. (audit Z07-003)
- **The SSH port migration gives the firewall apply time to finish.** `vpn-bot-ufw-apply apply` ran
  under a 60 s timeout and could be killed half way on a slow host; it gets 240 s, and
  `vpn-bot-ssh-port.service` `TimeoutStartSec` goes from 300 to 420 s. (audit Z07-002)
- **The UFW dead-man reads its proof from after the change, and a broken state is reverted.** An ssh
  login between arming and `ufw default …` no longer confirms the new policy (new state field
  `changed_at`; older states fall back to `armed_at`). A state with junk fields is reverted at once
  instead of crashing `deadman-check`, and the bot shows junk lists as unknown. (audit Z07-004, Z07-005, Z07-008)
- **`vpn-bot-ufw-apply restore` puts a snapshot back byte for byte.** A non-UTF-8 byte in a saved file
  no longer kills the rollback, and a file gone since the save comes back with its saved mode. (audit Z07-012)
- **`SSH_PORT` refuses the hysteria2 loopback ports**, `HYSTERIA2_AUTH_LISTEN` (8444) and
  `HYSTERIA2_STATS_LISTEN` (9999), even while hy2 is stopped. (audit Z07-010)
- **SSH port buttons and the relay port prompt.** Non-ASCII digits are a stale button or «not a port»,
  not a generic error; a relay confirm that fails before its steps still says why; two relays' statuses
  arriving together are both remembered, so neither is asked twice. (audit Z07-007, Z07-009, Z07-011)
- **The host check fsyncs `last.json` before the rename**, so a crash right after cannot leave an empty
  state file. (audit Z07-013)
- **Docs: the «called off» SSH port message and the networkd drop-in.** `docs/host-state*.md` say when the
  bot reports a cancelled migration; the comment of `deploy/networkd/10-keep-foreign-rules.conf` points at
  the deploy instead of a manual install and restart. (audit Z07-014, Z07-015)
- **Phase 2 deploys the commit Phase 1 tested.** It re-resolved `origin/main`, so a fetch during the
  ~15 min Phase 1 (the wizard's plan, `CHECK=1`) shipped an untested commit; `origin/main` is resolved once
  into a SHA that the worktree, the no-op check and Phase 2 all use. (audit Z08-003)
- **AWG applies work again in the helper-nonroot model.** The helper fed `awg-quick strip` a file named
  `.awg0.conf.<n>.strip`, a name awg-quick refuses (it must be `<iface>.conf`), so every apply failed; the
  xray helper makes every directory it creates 0755, so xray (User=nobody) can reach a config on a fresh
  host. (audit Z08-014, Z08-024)
- **A cancelled `ShellRunner.run()` kills its child** and drains its reader tasks instead of leaving the
  process running and the tasks pending. (audit Z08-006)
- **deploy.sh: listen probes and backup rotation.** The probes matched a port in `ss`'s Send-Q column too, so
  a port equal to any socket's backlog (128, 511, 4096) read as bound; they read the Local Address column
  only. The start-of-deploy rotation runs under the deploy lock, so a deploy refused as busy cannot delete
  the archive a running `ROLLBACK_ARCHIVE` restores from. (audit Z08-012, Z08-013)
- **`backend-config-sync.py install-xray` cannot lose a key or the config.** It holds the bot's and the
  helper's locks from the read to the replace, fsyncs the file and the directory, and bounds
  `xray run -test` at 60 s. (audit Z08-010)
- **Docs and comments of the helper mode.** The `PrivilegedHelperRunner` sudoers example, the unit the user
  script names, the hysteria cert pipeline and unit source, the log-scan allowlist header. (audit Z08-017,
  Z08-018, Z08-019, Z08-020)

- **The fallback mode's automatics see an RU relay cut from main.** `relay_cut()` counted a relay's own
  check exit 13/14 only when the agent check was not ok, but the health loop judges 13/14 ok, so the main
  case — main still reaches the agent over SSH, the relay cannot reach main — never counted and neither
  the automatic switch nor its suggestion fired. The test built that probe by hand and stayed green.
  (`services/fallback_auto.py`; audit Z09-001)
- **`vpn-relay-apply` runs one changing command at a time.** `apply`, the timer's `resolve`, the dead-man's
  `input-off` and `input-confirm` were not serialized: a timer re-apply could stop the dead-man another
  apply had just armed for a new TCP set. They now share an flock (`/run/vpn-relay/apply.lock`,
  `RELAY_LOCK_WAIT`); a run that does not get it does nothing and exits 21, `input-off` still removes the
  input table. `vpn-relay-resolve.service` got `TimeoutStartSec=5min`, so one hung run no longer stops
  the timer for good. (audit Z09-002, Z09-004)
- **A relay's «📄 Лог обновления» fits the bot's answer limit.** The agent read 96 KiB of the deploy log,
  but JSON escaping can make that six times longer than the 200 000 characters the bot keeps, and the
  answer arrived truncated and unreadable. The text is now cut by its encoded length.
  (`scripts/vpn-relay-agent`; audit Z09-005)
- **Relay bookkeeping stays bounded and a failed «Подтвердить» no longer leaves a relay busy.** A host key
  learned for a pairing is dropped when the code is cancelled or expires; the proxy errors remembered as
  told keep the last 8 per port; `finish_ssh_port` releases the relay when its first progress step fails
  and refuses an uninstalled agent like every other call. (`services/relays.py`, `services/fallback.py`;
  audit Z09-006, Z09-007, Z09-010)
- **Relay code comments point at the English `docs/relay.md` headings**, the docstring of
  `only_input_filter_failures` says where it differs from the agent's rule, and the agent passes
  `ruff check` again. (audit Z09-011, Z09-012, Z09-014)

- **The sidecars open `vpn.db` again whenever they have no connection.** After a failed reopen they kept
  comparing inodes: once the fixed file reused the old inode number, hy2_auth refused every handshake until
  a restart, and the subscription store raised an uncounted `RuntimeError` per request for a missing file.
  A failed `busy_timeout` no longer leaks the connection; the read-only close skips the WAL checkpoint,
  which could only fail. (audit Z10-006, Z10-018, Z10-020)
- **The sidecars refuse a bad configuration in one line and exit 1.** The subscription endpoint read its
  TLS pair inside the running loop and died on an `EADDRINUSE` traceback for a busy port or a public port
  equal to the bind port; it now checks all of it before binding. hy2_auth does the same for a listen
  address off loopback. (audit Z10-008, Z10-009)
- **Subscription responses stay well-formed.** A header value with a control character (a hub host edited
  by hand) gives the empty 404 and an error line instead of a dropped connection; `expire=` takes the
  earliest child expiry by instant, not by text; the «served» line counts the links really served; a
  switched-off endpoint reads no hub networks. (audit Z10-011, Z10-012, Z10-019, Z10-021)
- **`GET /health` is `Cache-Control: no-store`** and `tests/test_health_server.py` covers it. (audit
  Z10-023, Z10-024)
- **Z10 tests bind nothing off loopback and need no free port**: the public-listener tests started a TLS
  site on every interface of the host running Phase 1; the closed-port test holds its port; the
  oversized hy2 body test requires the `200 {"ok": false}` contract. (audit Z10-016, Z10-017, Z10-022)
- **`docs/subscription*.md` match the code**: the IPv6 /64 client, the per-token bucket through a hub, the
  15 s idle timeout, the start refusals (the unit is retried, not `failed`) and the Russian «Логирование»
  section. (audit Z10-025, Z10-013)
- **The WARP reassert timer no longer cuts AWG clients off after a teardown.** It re-added the client
  rule every 5 minutes after `del`, a rolled-back `add` or a legacy fallback, sending clients into the
  tunnel without NAT; it now acts only while `add` is in effect. (audit Z11-002)
- **Split apply restores the direct NAT before it removes the tunnel default**, so a failure half-way no
  longer leaves clients without NAT; the endpoint pin works on a point-to-point uplink; fwmark values are
  checked strictly. (audit Z11-003, Z11-014, Z11-015)
- **A non-default `AWG_NETWORK` is diverted through WARP.** The routes and split helpers hardcoded
  `10.0.0.0/24`; they read the subnet from `awg0`'s connected route now. (audit Z11-004)
- **A split-list change the guards refuse is not kept in the database.** Add, delete, exclude and
  un-exclude wrote first and kept the row after a refusal, so every later refresh hit the cap; the row is
  now taken back. Exclusions are canonical CIDRs. (audit Z11-005, Z11-021)
- **Feed parsing is bounded and off the event loop**: at most 200 000 prefixes per feed and 20 invalid
  samples; parse, merge and the batch feed-origin lookup of `/warp_split_del` run in a thread. (audit
  Z11-007)
- **WARP split alerts reach the admins.** Feed errors and helper output went unescaped into HTML messages
  and Telegram refused them; the refresh alert is translated; the alert ledger is bounded. (audit Z11-009,
  Z11-022)
- **The install helper rewrites the config the way awg-quick reads it**: every `DNS` and `Table` line in
  any case and indentation, one `Table = auto`, every `AllowedIPs` line. (audit Z11-010, Z11-011, Z11-012)
- **`vpnbot-hy2-warp-mark verify` checks the hysteria listener exemption** (the RETURN rule) too. (audit
  Z11-017)
- **`/warp_split_add|del` and the panel keep their report within Telegram's limit**, and the panel's
  delete report follows what the apply did. (audit Z11-018, Z11-019, Z11-029)
- **The legacy WARP monitor retries a route flip that failed**, survives a ping that exits during its
  kill, and reads awg's `Now` and `year` handshake ages. (audit Z11-023, Z11-024, Z11-025)
- **`make update-hashes` runs again**: pip-tools 7.6.0 crashed under the pinned pip; 7.7.0 with pip 26.3
  works, and `UPGRADE_PACKAGES="…"` moves named packages only. `scripts/sync-constraints.py` keeps
  `pkg[extra]==ver` pins. (audit Z12-002, Z12-024, Z12-032)
- **Test helpers**: `FakeTimer.parked()`/`advance()` fail after 30 s instead of hanging to the 120 s
  timeout; the QUIC datagram cases get ids (a 4,882-character node id); the `.env.example` port check
  reads `*_SERVER`. (audit Z12-028, Z12-029, Z12-030, Z12-031)
- **`.gitignore` keeps `data/.gitkeep`, no longer hides source directories such as `tests/data/` or
  `services/backups/`, and ignores SSH private keys.** (audit Z12-021, Z12-022)
- **CHANGELOG and configuration notes**: 3.0.0 had two `### Changed`; `[Unreleased]` links its changes;
  mypy ignores missing imports of qrcode only (the four other packages listed ship `py.typed`); the
  pytest-timeout comment no longer sizes the ceiling on a test that is no longer slow. (audit Z12-033,
  Z12-036, Z12-039)
- **The second MTProto link of a `dd`-prefixed secret was `dddd…`** (Z04-039): links are built from the
  normalised key.
- **The admin's MTU step accepted 1–575**, which the service then refused at the end of the wizard: it
  takes 576–1500 like the user's.
- **More than 400 failing expired keys starved every later one**: the window that grew past each failure
  stopped at the repository's 500-row cap, so the keys behind it were never reached.
- **`validate_subscription_ready` refuses `SUBSCRIPTION_PUBLIC_PORT` = `SUBSCRIPTION_BIND_PORT`** with the
  subscription on (the check lived only in `subscription_server/config.py`).

## [3.4.1](https://github.com/Egor051/vpnbot/releases/tag/v3.4.1) — 2026-12-09

### Changed

- **AWG keys take an MTU of 576–1500.** Values below the IPv4 minimum gave a tunnel that cannot carry
  full-size packets; the create wizard and the service refuse them. Existing keys keep their MTU, and a
  malformed stored MTU is reported as a corrupted config instead of failing the key card.
  (audit Z03-011, Z03-019)
- **The anomaly detector groups IPv6 clients by their /64.** Each temporary privacy address of one
  client counted as a network of its own and raised false alerts and auto-revokes; an IPv4-mapped
  address (`::ffff:a.b.c.d`) is read as IPv4, and bracketed dual-stack sources are parsed.
  (audit Z04-009, Z04-026, Z04-049)
- **Server traffic in the status panel counts hardware interfaces only.** Tunnel, WARP, docker and veth
  interfaces were added on top of the uplink carrying the same bytes, up to doubling the shown speed;
  with no hardware interface left, all but `lo` are counted. (audit Z04-010)
- **The wizard's own time and the zone's helper scripts are checked.** A run's plan TTL, report give-up
  and self-check interval read the service's clock instead of `datetime.now`; the wizard helpers pass
  ruff and `mypy --strict`, and `vpn-bot-protocol-uninstall` passes shellcheck (no behaviour change).
  (audit Z05-026, Z05-029, Z05-030, Z05-031)

### Security

- **«Одобрить» no longer unblocks users or demotes moderators past TOTP.** The ungated approval
  button called `set_role(APPROVED_USER)` for any role; it now acts on a pending user only, and the
  moderator toggle no longer makes a blocked or pending user a moderator. (audit Z02-001)
- **A command typed at a TOTP prompt is no longer a wrong code.** `/cancel`, `/help`, `/admin` counted
  as failures (five locked the superadmin out and alerted everyone); a command now leaves the code
  step and runs. (audit Z02-003)
- **Key-config temp files are private without changing the process umask.** The Xray and AWG adapters
  switched the process-wide umask around temp files, so files created concurrently inherited it; the
  AWG validation file is now opened `0600` with `O_EXCL|O_NOFOLLOW`. (audit Z03-012)
- **Service, interface and tag names with control characters are refused** before they reach a
  `systemctl`, `awg` or `xray` argument. (audit Z03-018)
- **The ip2asn refresh stays on HTTPS and is size-capped.** `curl -L` followed redirects to plain http,
  where the ASN table could be swapped; redirects are now HTTPS-only with TLS 1.2+, and a decompressed
  table over `IP2ASN_MAX_BYTES` (default 200 MiB) is refused, so a gzip bomb cannot fill the disk.
  (audit Z04-029, Z04-030)
- **The MTProxy root wrapper runs isolated and passes on only valid values.** Shebang
  `/usr/bin/python3 -I`; non-ASCII digits, a bad run user and non-object entries are refused, and secrets
  that are not 32 hex digits are skipped without being printed. Reinstall the wrapper after updating.
  (audit Z04-033, Z04-034)
- **MTProto secrets must be exactly 32 hex digits**, and a managed-file restore reads only files inside
  its own backup directory, never a symlink. (audit Z04-017, Z04-019)
- **The full-backup snapshot is written through directory descriptors.** In helper-nonroot mode the
  bot user owns `/run/vpn-bot`, and root chmod/chowned the snapshot's directory and temp file by path:
  swapping either for a symlink handed the bot any file. The helper now opens, writes, settles and
  verifies the snapshot with `O_NOFOLLOW` descriptors. (audit Z05-001)
- **The first-setup domain step asks for the TOTP code.** Typing a domain wrote the DNS A record and
  started the certificate run before any code was asked; the typed domain also needs a still-valid
  elevation. (audit Z05-002)
- **A restore refuses crafted snapshots.** A record beneath a symlink or file record of the same snapshot
  is refused (it would be written through the link), and only cron lines of acme.sh's own form are
  merged. The backup guide states the restore's trust model in helper-nonroot mode. (audit Z05-008,
  Z05-016, Z05-017)
- **Wizard downloads and artifacts stay where they belong.** Release downloads follow redirects to https
  only, and an artifact name from a status file that is not a plain name is never read. (audit Z05-015,
  Z05-019)
- **A certificate permission repair never follows a symlink.** When only a reader's file permissions
  were wrong, `vpn-bot-cert` chmod'ed it by path as root; a file swapped for a link would have had the
  mode set on the link's target. The mode is now set through an `O_NOFOLLOW` descriptor of a regular
  file. (audit Z06-010)
- **A failed Cloudflare token write leaves no copy of the token behind.** The temporary file is removed
  when the write or fsync fails, and the directory is synced after the rename. (audit Z06-012)
- **A tar.gz site upload holds at most 2000 entries, like a zip.** An archive of directory headers alone
  made ~130 000 directories in the staging area before anything refused it. (audit Z06-016)

### Fixed

- **Button presses during maintenance show the banner again.** The default banner exceeded the
  200-character alert limit, so every answer failed; alerts are plain text and capped. (audit Z02-002)
- **A broadcast whose leftovers are only skipped completes.** Skipped recipients kept the batch
  «failed» and unfinished forever. (audit Z02-004)
- **The FSM storage no longer keeps a record for every user who ever wrote.** Empty records and expired
  sessions are dropped by the hourly cleanup. (audit Z02-005)
- **A refused note says why instead of «internal error».** The admin note inputs check the note at
  their own step and keep the prompt. (audit Z02-006)
- **`unblock_user` refuses a user who is not blocked**, re-checked inside the write transaction.
  (audit Z02-008)
- **The rate-limit refusal is shown in the user's language.** (audit Z02-009)
- **Trial decisions reach the owner in their language**, with the real trial length. (audit Z02-010)
- **Notices to other users use the recipient's language**: access decisions, block notices, keys for a
  pending owner, new requests for the admins. (audit Z02-011)
- **The unblock risk reasons are localized.** (audit Z02-012)
- **The typed maintenance banner must be text, not a command, of at most 3500 characters.** A sticker
  or an unknown command no longer switches maintenance on and broadcasts it. (audit Z02-013)
- **A new TOTP gate no longer inherits an abandoned one**, which resumed the wrong action or screen.
  (audit Z02-014)
- **A broadcast does not wait out a flood-control back-off over 60 s**; the delivery fails and stays
  retryable. (audit Z02-015)
- **The TOTP lockout alert reaches each superadmin in their language.** (audit Z02-016)
- **`vpn-bot-totp-reset` reads a relative `DB_PATH` under `/opt/vpn-service`**, as the bot does.
  (audit Z02-017)
- **The truncation marker of long messages is localized.** (audit Z02-018)
- **Config backups no longer delete the operator's own `.bak` files.** Retention after each AWG write
  pruned every `<name>.*.bak`, including the operator's and the helpers' copies; it now prunes only the
  bot's own. (audit Z03-002)
- **Keys whose revocation fails no longer block other expired keys.** They stayed first in line and filled
  every batch; each run now reads past them. (audit Z03-003)
- **An interrupted bundle creation leaves no stray keys.** A child whose attach failed, and the children
  of a cancelled creation, are now rolled back. (audit Z03-004, Z03-016)
- **The health report cannot hang on `systemctl`.** The check runs through the shell runner with a 10 s
  timeout, and the line for a removed backend is in English. (audit Z03-005, Z03-022)
- **Removing an AWG peer by key keeps the managed markers intact**, so the next peer can still be
  removed, and an indented marker is no longer written twice. (audit Z03-006, Z03-017)
- **Hysteria2 trial keys open their config and QR.** The trial reveal sent them down the AmneziaWG path
  and showed an error. A malformed key id gets the stale-button alert, and an id too large for SQLite
  reads as «not found» instead of an internal error. (audit Z03-001, Z03-020)
- **Key config cards and the degraded-backend refusal are in the user's language.** (audit Z03-008,
  Z03-009)
- **Hysteria2 links put an IPv6 server address in brackets**, so clients can parse them. (audit Z03-010)
- **VLESS TCP links keep the flow they were issued with** when `XRAY_FLOW` changes, on the key screen and
  in the subscription. (audit Z03-015)
- **Smaller fixes:** the config file lock closes its descriptor when a waiter is cancelled; the XHTTP
  guide lists the real `multi` xmux values; two bundle docstrings match the code. (audit Z03-013,
  Z03-014, Z03-021)
- **SOCKS5 startup reconcile no longer degrades the module after every restart.** A failed apply whose
  Linux user survived next to a newer live access was activated against the unique index; the leftover
  user is removed instead, the stored password is set before activating, and a failed create removes
  its half-created user. (audit Z04-001, Z04-002, Z04-003)
- **Blocking a user finishes an unfinished SOCKS5 delete** instead of marking it revoked and leaving its
  Linux user behind. (audit Z04-014)
- **Anomaly alerts are neither lost nor repeated early.** The cooldown survives a quiet hour, error text is
  HTML-escaped, a flood-control wait of up to 60 s is retried once, and log lines from the second of the
  last scan are counted. (audit Z04-006, Z04-007, Z04-025, Z04-027, Z04-041)
- **The ASN table loads off the event loop.** The ~500k-row parse ran inside the async scan after each
  daily refresh and froze the bot; it now loads in a worker thread into an atomic snapshot, and a lookup
  never waits for it. (audit Z04-008, Z04-028)
- **Monitoring figures are right.** CPU% no longer counts guest time twice; new and reset counters count
  as online and the backends are polled concurrently; the dashboard lists `DELETE_FAILED` as stuck, uses
  the injected clock and adds the `-wal` file to the database size.
  (audit Z04-011, Z04-012, Z04-013, Z04-023, Z04-024, Z04-045)
- **Hysteria and Xray stats keep their contracts.** The 8 MiB body cap is enforced while reading, a
  timeout or an `Infinity` value reads as unavailable, and Xray error output is truncated.
  (audit Z04-020, Z04-021, Z04-022)
- **Proxy issue re-checks the module at confirmation.** SOCKS5 links bracket IPv6 hosts, MTProto links are
  URL-encoded, and the direct-mode MTProxy status checks the port once instead of waiting out the apply
  timeout. (audit Z04-015, Z04-016, Z04-018, Z04-050)
- **The ip2asn refresh installs where the bot reads and survives a crash.** The table goes to
  `IP2ASN_DB_PATH` unless `IP2ASN_DEST` overrides it, and is synced before the rename.
  (audit Z04-031, Z04-032)
- **The managed MTProxy docs match helper mode.** The install snippet no longer re-creates the checkout's
  `scripts/` directory as `0700`; the helper-mode modes (root:vpn-bot `0750`/`0640`) and the helper's
  `<name>.<time_ns>.bak` backups are described, with rollback steps for each mode.
  (audit Z04-004, Z04-005)
- **A wizard run that cannot be launched is no longer retried forever.** First setup stops after three
  launch failures in a row instead of a new failed run every 3 s, and the after-boot report is tried
  once per boot instead of alerting every 30 s. (audit Z05-004, Z05-005)
- **A protocol module goes off before its keys are purged.** Keys created during a long purge outlived
  the disable; the purge wiring is checked first, so a module without it is left untouched. A failed
  disable or enable is shown in the panel instead of being lost. (audit Z05-003, Z05-011)
- **The protocol helper's deadline holds while it is silent.** A hung install was only stopped by the
  runner, leaving the helper alive and racing the rollback. (audit Z05-007)
- **A wizard report is delivered once.** Its hooks (UFW apply, audit) ran again on every retry, and a
  failed file upload made the whole report undelivered and re-sent for a day. (audit Z05-009, Z05-021)
- **The bot stays responsive while a backup is encrypted, decrypted or staged**, and an offsite artifact
  over Telegram's 50 MiB upload limit is not sent; the log says why. (audit Z05-010, Z05-028)
- **Malformed wizard input is refused, not fatal.** A junk count or artifact line in a status file, a
  helper answer over the size limit (cut into invalid JSON before), a crafted backup manifest's
  counts, a non-text `names` list and an out-of-range rollback button no longer raise.
  (audit Z05-012, Z05-013, Z05-022, Z05-023, Z05-024)
- **Cancelling a finished first setup says it is finished** instead of «cancelled». (audit Z05-014)
- **Wizard helpers: clean restores, quoted database paths, the dump's commit.** A failed file restore
  leaves no temp file and syncs before the rename; a `DB_PATH` with `#` or `?` opens the right file
  read-only; the diagnostic dump shows `HEAD` (it was redacted as a secret); the dead-man's docstring
  says what it stops. (audit Z05-018, Z05-020, Z05-025, Z05-027)
- **The Phase 1 pytest no longer runs out of memory on a 1 GiB host** (tests only). A `bytes`
  parametrize argument without ids is rendered into the node id with `repr()`: the 20 MiB case of
  `test_stage_refuses_what_is_no_archive` was an 83,886,172-character node id, and test_site_helper.py
  built ~90 MB of archives at import. The case now has an id and builds its payload inside the test, the
  big archives of test_site_helper.py are built lazily, and collection fails with a short message when any
  node id is longer than 8192 characters. Peak RSS on Python 3.12, `--collect-only`: 635–647 → 254 MiB;
  the full run: 2139 → 440 MiB.
- **One «обновите ключ» broadcast at a time, and none lost.** A double tap sent the IP-change, REALITY
  or compromise notice twice, and a failed user lookup ended the broadcast after the notice was cleared.
  A second tap is now refused (`ipc_notice_busy`), the notice is claimed under a lock and kept when
  nothing was sent, and the admin sees the service's own reason. (audit Z06-003, Z06-004)
- **The IP-change and domain-change wizard answers stay valid JSON.** An answer over 60000 bytes was cut
  mid-JSON (the helper could not read it); it is now a readable refusal, and the services no longer keep
  every answered nonce in memory. (audit Z06-001, Z06-002)
- **The bot's A records are written one at a time.** The failover and a wizard run writing one name at
  once could both create a record, after which every write was refused for «two A records».
  (audit Z06-008)
- **The REALITY shortId rotation keeps changes made to a key while it runs.** Each key is read again
  right before its payload is rewritten. (audit Z06-005)
- **The decoy site screens stay responsive and within Telegram's limits.** The uploaded archive (up to
  20 MB) is written off the event loop, and «📄 Список страниц» cuts a path to 80 characters, so 40 long
  paths no longer exceed 4096 characters. (audit Z06-006, Z06-007)
- **The certificate and site helpers accept an IDN top-level domain in punycode.** A name such as
  `vpn.example.xn--p1ai` (.рф), which the bot accepts, was refused once the run was planned.
  (audit Z06-009)
- **The zone's helpers fail in their documented way.** `vpn-bot-cert` turns an unexpected OSError into
  exit 5 with JSON, `vpn-bot-domain-stats` reads Xray's log line by line and survives logrotate, and a
  Cloudflare zone without an id is an API error. (audit Z06-011, Z06-013, Z06-015)
- **The decoy freshener reads a quoted `masquerade.type`.** `type: "proxy"` was taken for a layout to
  mirror and wrote a stale second copy of the site. (audit Z06-014)

## [3.4.0](https://github.com/Egor051/vpnbot/releases/tag/v3.4.0) — 2026-12-02

### Added

- **«🧙 Мастер настройки → 🔑 Ротация REALITY», «🚨 Компрометация», «⬆️ Xray / Hysteria2»**
  (docs/reality-rotation.md, docs/compromise.md, docs/core-update.md). Step 0 found: the REALITY private key
  is ONE per inbound (no grace for a key) but shortIds are a list (a grace for a shortId); every key STORES
  its shortId in `payload.short_id` — also with `XRAY_MANAGE_SHORT_IDS=false` — and the links and the
  subscriptions render it from there, so a new `XRAY_SHORT_ID` alone changes nothing for them (the bot
  moves the keys); hysteria has no `-test`; the claim code is single-use, only its sha256 is stored and it
  is inert once a superadmin exists; the core binaries are "known unmanaged" (installer-owned), not
  MANAGED_HOST_FILES.
  - **`reality`** (helper `vpn-bot-wizard-reality`, new parameter kind `sid`): a new X25519 key (generated on
    the host, the public half by the protocol installer's pure-Python RFC 7748 code — never on an argv; the
    private key only in a 0600 artifact, scrubbed after the run) and/or a new shared shortId, the shortId
    with a grace and «🏁 Завершить grace» (`stage=finish`). The plan says what breaks and for how many
    users; apply under a dead-man (`xray run -test` before the swap); verify: config and `.env`, the
    listener, `s_client`, a handshake of xray AS A CLIENT on loopback with the new key and shortId (and the
    old shortId in the grace); rollback field by field. The bot moves the keys' stored shortId (journaled,
    put back on a failure) and arms «📣 Разослать «обновите ключ»» for the links imported by hand.
  - **`compromise`** (helper `vpn-bot-wizard-compromise`): checkboxes — Hysteria2 / SOCKS5 passwords,
    subscription tokens, REALITY (no grace), the TOTP key (re-encryption: the key file holds the new and the
    old key while the bot re-encrypts — MultiFernet —, then the new one) and a leftover claim file; the
    preview «затронет N пользователей»; ONE broadcast at the end, a button per link. The bot's rotations are
    never undone; REALITY goes back only when it never passed its own check.
  - **`core`** (helper `vpn-bot-wizard-core`): the latest GitHub release of Xray or Hysteria2 with its
    changelog link, downloaded and checked against the release's `.dgst` / `hashes.txt` AND GitHub's asset
    digest; the new binary tested with the live config BEFORE the swap (Hysteria2: `server` on a copy of the
    config moved to loopback ports), the old one backed up, an atomic rename, the restart, verify (version,
    listener, `s_client`, a test client's handshake against a baseline taken before the swap), rollback to the
    previous binary. The version is pinned in `schema_meta` `core_versions` (no schema migration); the
    self-check's `core:<component>` reports an update, or a binary that is not the pinned one, in yellow —
    never red.
  - The lib: `spawn` / `reap` (a probe next to a step), `github_release` / `fetch_url` with the test seam
    `VPN_BOT_WIZARD_SELFTEST_RELEASES` (fixtures; a missing one is offline), `core_pins`. The bot:
    services/wizard_asks.py (the ask loop shared by the new modes), `TotpService.reencrypt_all`,
    `Socks5Service.rotate_password` (the adapter's `set_password`, stdin), `HysteriaService.rotate_secret`.
    The helpers are `required` OUT_OF_REPO_HELPERS of role main and INSTALL_HELPERS; TOTP actions
    `wizard_reality`, `reality_notice`, `wizard_compromise`, `compromise_notice`, `wizard_core`.
- **«🧙 Мастер настройки → ↩️ Откатить версию» and a relay's «↩️ Откатить релиз»** (docs/version-rollback.md,
  docs/relay.md). Step 0 found: a deploy backup's name carries the commit the deploy was GOING to, the
  version it holds (PREV_SHA) was recorded nowhere; `.venv.prev` exists only during a deploy; the deploy's
  `rollback()` restores the archive wholesale (host files included) and never the helpers; a relay never
  goes backwards and hands over to the target's own (older) deploy.sh; redeploy.sh always fetches.
  - **deploy.sh**: every backup gets a `.meta` (`prev_sha`, `schema`, `created`; 0600, rotated with it; an
    older archive's version is HEAD in the reflog just before its time). `ROLLBACK_LIST=1` lists them with
    the verdict; `ROLLBACK_ARCHIVE=<backup>` goes back to that version through `rollback()`'s own pieces —
    the data plane step (`dataplane_after_restore`), the start and health poll (`bot_start_health_poll`),
    the unit regression, the log scan (`post_start_log_scan`), now shared with the deploy's Phase 2 —: a
    backup of the current state first (a failure is `rollback()`), the tree on local main, the venv (the
    target's requirements; `.venv.prev` kept for a failure), the units of the archive and, ONLY when the
    target's schema is lower than the live one, the database with the files that mirror it (`.env`, the
    Xray / AWG configs, the MTProxy dir) — the plan names the data loss and the backup's exact time; an
    equal schema keeps the database. No fetch, no test gate, no helper / host file / other unit touched.
    `DEPLOY_ROLLBACK=1` (relay): back to an older release tag, no hand-over, host files left alone.
    redeploy.sh forwards both and, with `ROLLBACK_ARCHIVE`, runs HEAD's deploy.sh without a fetch.
  - **The wizard**: the mode `rollback` (helper `vpn-bot-wizard-rollback`, new parameter kind `backup`):
    the list (each backup's time, version, schema, whether the database is kept or goes back), a button per
    backup that can be taken, its plan, apply/verify through redeploy.sh with the deploy's steps, the report
    after the restart. Dangerous (`wizard_rollback`).
  - **The relay agent 7**: `rollback` — the newest release tag strictly behind the checkout, through
    `update`'s engine (`DEPLOY_ROLLBACK=1`); the bot's card offers it from agent 7 (`relay_rollback`).
  - **CI: the rollback drill** (`rollback-drill-e2e`, ubuntu-24.04): a deploy that breaks in the health poll
    is rolled back by deploy.sh and the bot runs the previous version; then the wizard's rollback after a
    good deploy (tests/e2e/run_rollback_drill_e2e.sh).
- **«🧙 Мастер настройки → 🔁 Безопасный ребут» and the report after a boot** (docs/reboot.md). The mode
  `reboot` (helper `vpn-bot-wizard-reboot`, `delay` 30–600 s): the gate — amneziawg installed by dkms for
  the kernel GRUB boots next (GRUB_DEFAULT / grubenv's saved_entry / submenu paths resolved in grub.cfg), no
  wizard run, deploy or relay update, no dpkg; reboot-required informs — then a transient timer whose job
  checks the gate again under the wizard's lock before `systemctl reboot` (an aborted one is told). The
  read-only mode `postboot` (helper `vpn-bot-wizard-postboot`): once per boot id, 150 s after the boot —
  listeners, WARP's table and rules against the intent and the proxies' egress (the self-check's own
  checks), the host's egress, failed units, warp-failsafe's log of this boot, NRestarts. After a safe
  reboot always; after any other boot (the scheduled `even-day-reboot.timer` — days 5, 10, … 30, not
  «even» days) on a deviation only or always: «📨 Отчёт после загрузки» in the wizard's menu
  (`wizard_postboot_report`). Dangerous (`wizard_reboot`). No schema change: the report runs with origin
  `scheduled`, the state lives in `schema_meta`.

- **«🧙 Мастер настройки → 💾 Бэкап и восстановление»: a full backup, a restore, and the move to a new
  server with no CLI but install.sh** (docs/backup-restore.md). Step 0 found that the offsite backup
  already sent three Fernet artifacts (the database, the recovery bundle, the system bundle — one key,
  `OFFSITE_BACKUP_ENCRYPTION_KEY`), none of them restorable (no format, no version, no manifest across
  them, `tar xzf` by hand, read by the bot process; the system bundle without acme.sh's `dnsapi/` hook and
  with `claim.json`). They stay; the FULL SNAPSHOT is a fourth artifact:
  - **The snapshot** (`scripts/wizard/vpn-bot-wizard-snapshot`, a library): ONE registry — the database
    (a consistent sqlite3 backup-API snapshot, `quick_check`'ed), `.env`, xray / hysteria / danted
    configs, nginx `conf.d` and the decoy site, `/etc/vpn-bot/tls`, `/root/.acme.sh` (the ACME account,
    the certificates, the DNS hook) and vpn-bot-cert's state, acme.sh's `--cron` line, `totp.key`, the
    relays' management SSH key (their pinned host keys are `relays.host_key`), the Cloudflare token,
    `/etc/amnezia` (WARP), the WARP split list and its off marker, the uninstall markers, MTProxy's env,
    the protocols and their versions; `NOT_STATE` with a reason for what never goes (the claim, SSH host
    keys, THIS host's wizard / deploy / host-check / installer state). A tar.gz with `FORMAT` +
    `manifest.json` (format version, the bot's id, every path's sha256, mode and owner by name).
  - **«📥 Скачать полный бэкап»** — the new read-only wizard mode `backup` (TOTP `wizard_backup`): root
    builds it into the bot's RuntimeDirectory (tmpfs), the bot encrypts it with the offsite key and
    sends `vpnbot_full_*.tar.gz.enc` into the chat; the plaintext is removed whatever the outcome. The
    offsite channel: every `OFFSITE_BACKUP_INTERVAL` to every superadmin (`OFFSITE_BACKUP_INCLUDE_FULL`,
    default `true`; a scheduler hook of the wizard's idle loop, `WizardService.add_scheduler`).
  - **«♻️ Восстановить из бэкапа»** — the new wizard mode `restore` (TOTP `wizard_restore`), on a fresh
    install after its claim or a working one: the document (≤ 20 MB), decrypted with this host's key or
    the key the superadmin sends (that message deleted at once), refused when of another key / damaged,
    older than 30 days, not a full snapshot, a newer format or schema, ANOTHER bot; the plan (what is
    replaced / created / removed, `.env` keys by name, the protocols to install, the schema, the
    superadmins, the IP change); apply under a dead-man: THIS host's own snapshot first, the bot stopped,
    the files laid out (`BOT_TOKEN` / `TELEGRAM_API_BASE` stay this host's), the database replaced and
    migrated by `init_db.py` with this host's wizard runs carried over, the protocols installed by
    `vpn-bot-protocol-install` KEEPING the restored configs, the SOCKS5 accounts, the services started;
    verify (the bot, the schema, every protocol's verify, the self-check); the rollback lays THIS host's
    snapshot back. The superadmins come from the backup; the claim is closed; UFW follows the restored
    modules.
  - **The move**: when the backup's address is not this host's, «🌐 Смена IP» starts by itself once the
    restore's unit is gone (confirmed by the restore's own confirmation), then every relay with an agent
    is re-pointed through it (`apply` with its own target and ports — the moved name resolved now). The
    drift detector keeps quiet meanwhile (`schema_meta` `restore_chain`).
  - The three helpers are `required` in `OUT_OF_REPO_HELPERS` (role main) and in `install.sh`'s
    `INSTALL_HELPERS`. Tests: the registry (`tests/test_full_backup_registry.py` — every state path the
    code names is in it or in `NOT_STATE`), the helpers on two fake hosts (`tests/test_full_backup_restore.py`
    — the move, every refusal, a failure half way rolled back, an old schema migrated), the bot's part
    (`tests/test_full_backup_service.py`). CI: `setup-e2e` now issues two keys and takes the full backup;
    the new `restore-e2e` job restores it on a clean runner — the keys and their links byte for byte, the
    self-check green. The mock Bot API learned documents (`sendDocument`, `sendPhoto`, `getFile`, uploads).

- **A domain change between two Cloudflare zones of the bot's token** (docs/domain-change.md,
  docs/certificate.md «Names in several zones») — e.g. `example.org` → `example.net`, both in the bot's
  account: the grace's ONE certificate carries names of both zones. acme.sh's `dns_cf` cannot validate that
  (one `CF_Zone_ID` for every name of a run, and with none it falls back to `account.conf`'s and saves the
  token there), so:
  - **`vpn-bot-cert issue` / `renew` take `--zone ZONE[,ZONE…]`**: every name belongs to the longest zone it
    is under (a name under none is refused before acme.sh), each zone's id is asked with the bot's token and
    PINNED by the helper. Names of one zone keep `dns_cf` + `CF_Zone_ID` exactly as before; names of several
    go through the helper's own acme.sh DNS hook `/root/.acme.sh/dnsapi/dns_vpnbot_cf.sh` (root 0600, no
    shebang — acme.sh's upgrade rewrites dnsapi shebangs), which calls the new verb `vpn-bot-cert dns-hook
    add|rm --zones zone:id,… -- <fulldomain> <txt>`: the `_acme-challenge` TXT record created / deleted (only
    the record holding that value) in the name's pinned zone, with the bot's token read from its file — no
    `account.conf` is ever read, no token handed to acme.sh. The pins are written to the domain's conf
    (`VPN_BOT_CF_ZONES`; no `CF_Token` / `CF_Zone_ID` there), so every renewal — cron's included — validates
    the same way; `renew --force --zone …` writes the hook again and re-pins. `--expect-*` and the rollback per
    group are unchanged. `status` shows such a domain's DNS (`dns_vpnbot_cf`), its token as the bot's, and a
    red problem for a missing / foreign hook file or a name without a pinned zone.
  - **The domain mode**: the new parameter `old_zone` (kind `zone`, both mode tables; "" = the same zone);
    `cert_plan` accepts a name in either zone, `vpn-bot-cert issue` gets both; the grace state keeps
    `old_zone` for «🏁 Завершить». `DomainChangeService.start()` takes a new domain in another zone of the
    token and runs `DnsService.check_token` on BOTH zones first (visible, readable, a TXT probe in each);
    an old domain in no zone of the token (another DNS provider, duckdns → Cloudflare) is still refused
    (`dom_err_other_zone`, reworded).
  - **«🔐 Сертификат и DNS»**: issue / renew carry every zone of the names (the cert mode's `zone` is of the
    new kind `zones`, both tables); a name in no zone of the token is refused before a plan
    (`cert_err_other_zone`, reworded); a new token is checked against every zone of the certificate's names
    (`check_token` takes several names; `DnsZoneNotFound` / `dns_err_no_zone` tell «no zone» from an API
    failure).

- **«🧙 Мастер настройки → 🌐 Смена домена»: the server's domain moves from the bot** (docs/domain-change.md) —
  the repeatable version of the move duckdns → vpn.example.net made by hand (vless-selfsteal d1-d3). The new
  wizard mode `domain` (`scripts/wizard/vpn-bot-wizard-domain`, parameters `stage` = `add` | `finish`, `old` /
  `new` of the new kind `name` — ONE DNS name — and `zone`, in both mode tables; `OUT_OF_REPO_HELPERS`
  required on main, `INSTALL_HELPERS`). Each stage is plan → apply → verify → rollback, dangerous (TOTP
  `wizard_domain`); the bot's part through the wizard's asks (services/domain_change.py), each write
  journaled first and put back by an after-finish hook.
  - **Step 0 measured** where the domain lives: the certificate's SAN (vpn-bot-cert; hysteria's `sniGuard`
    `dns-san` refuses an SNI outside it), REALITY `serverNames`, the `server_name` of the vhost on
    127.0.0.1:8443, `.env` `XRAY_SNI` / `XRAY_SERVER_NAME` / `HYSTERIA2_SNI` — the subscription's host IS
    `HYSTERIA2_SNI` (no setting of its own) —, `XRAY_PUBLIC_HOST` / `HYSTERIA2_HOST` when names, the bot's A
    records, the failover set, the direct links' name, a relay's forward and its `RELAY_CHECK_SNI` (set only
    by hand until now: no agent command, not in the agent's facts).
  - **«➕ Добавить новый домен» (`stage=add`) — the grace**: the bot's A records for the new names first
    (proxied=false, TTL 60; the failover set gets each old name's twin), the certificate reissued with every
    old name AND its twin (its own name kept), then a dead-man (`--on-active=2400`, armed after the
    certificate, which changes no network), Xray's serverNames + the new names (under the bot's
    `ConfigFileLock`, `xray run -test`, restart), nginx's `server_name` (the new names first, `nginx -t`,
    reload), `.env`, then the relays (`apply target=` for a forward to an old name; RELAY_CHECK_SNI through
    the agent). verify: the SAN, every reader, a TLS handshake on 127.0.0.1:8443 with each new AND old name,
    DoH, a relay's verified check with the new SNI; green restarts the bot and the subscription endpoint.
  - **«🏁 Завершить» (`stage=finish`)** after its own confirmation with the counter (TOTP `domain_finish`):
    only the names under the old domain go — serverNames, `server_name`, the certificate (renamed to the new
    name when its own name was an old one; the old acme.sh domain released and moved aside), the A records
    the bot owns, the failover set's old names. Refused while `.env`, the direct links or a relay still name
    the old domain.
  - **The migration counter** on the mode's screen, per day: Xray's XHTTP connections by SNI — the new
    read-only root helper `scripts/vpn-bot-domain-stats` (sudoers `VPN_BOT_DOMAIN_STATS`: exactly `--json`;
    `/var/log/xray` is nobody's 0700) counts the `realName = <sni>` lines of Xray's error log —; the
    subscriptions fetched through each host (the endpoint writes token fingerprints per day and Host to
    `/run/vpn-bot-subscription/hosts.json`, `subscription_server/hosts.py`); the standalone keys (direct and
    relay) issued before the grace, with «📣 Разослать «обновите ключ»» (TOTP `domain_notice`).
  - **Where the prompt and the code differ**: one certificate is one Cloudflare zone, so the old and the new
    domain must be in the same zone of the bot's token — a move across zones/providers (duckdns →
    Cloudflare) is refused at once; Xray logs a REALITY client's SNI only on the XHTTP fallback path
    (`realName`), a Vision client's and a Hysteria2 client's nowhere — the screen says what it cannot see.
  - **vpn-bot-cert `issue --rename-from OLD`**: the certificate's name may change only when the caller names
    the current one (the finish); any other is refused before acme.sh runs.
  - **The relay agent 6: `check-sni sni=<name>`** — RELAY_CHECK_SNI kept only when `vpn-relay-apply check`
    (its verified TLS handshake to main) passes with it; `check_sni` in `status`. The bot's whitelist
    (services/relay_ssh.py) and `RelayService.set_check_sni`.
  - No schema change: the state lives in `schema_meta` (`domain_change`, `domain_plan`, `domain_journal`,
    `domain_sni_counts`, `domain_sub_hosts`). Audit: `domain_dns_applied`, `domain_applied`,
    `domain_verified`, `domain_add_succeeded`, `domain_finish_succeeded`, `domain_rolled_back`,
    `domain_notice_sent`, `relay_agent_check_sni`.

- **«🧙 Мастер настройки → 🌐 Смена IP»: the main server's new IPv4, from the bot** (docs/ip-change.md).
  When the hoster moves the server, everything that names the old address points at nothing; the
  new wizard mode `ipchange` (`scripts/wizard/vpn-bot-wizard-ipchange`, parameters `old` / `new` of
  the new kind `ipv4` in both mode tables; `OUT_OF_REPO_HELPERS` required on main,
  `INSTALL_HELPERS`) finds it, plans, applies step by step, verifies from outside and rolls back.
  Dangerous: TOTP before the plan and before «✅ Применить».
  - **The plan names every dependent point** (measured in step 0): `.env` keys whose value IS the old
    address (`XRAY_PUBLIC_HOST`/`XRAY_SERVER_ADDRESS`, `HYSTERIA2_HOST`, `AWG_ENDPOINT_HOST`,
    `SOCKS5_HOST`, `MTPROTO_HOST`, `DEFAULT_PROXY_HOST`; a DNS name is left alone), the WARP
    anti-loop route `<endpoint>/32 via <gateway>` in the main table and table T, the bot's own A
    records (`dns_records`: the hub's origin, the first setup's domain), the failover set's names
    while the fallback mode is off, the `failover_main_ipv4` override. Shown, never edited: UFW rule
    lines and host files that still name the address (danted, xray, hysteria, nginx, netplan, AWG,
    `/etc/hosts`), a relay without an agent. Refused: the new address not on the WAN interface, no
    Cloudflare token for records that must move, old = new.
  - **apply** arms a dead-man first (`systemd-run --on-active=1900`), rewrites `.env` in place
    (backup, comments and mode kept) and the WARP route in both tables; the bot's part — its
    database, its token — is asked through the wizard (new `ask_bot` in `vpn-bot-wizard-lib`: an
    `ask` line, the bot's answer in `/run/vpn-bot/wizard/<run>.<nonce>.json`, read with
    `O_NOFOLLOW`, only the bot's own file, data never a command). Each DNS write is journaled first;
    a record that points elsewhere is refused. **verify** checks the host, then from outside: a
    relay's agent (the hub first) forwards to the new address after its re-resolve and its own check
    reaches `XRAY_PUBLIC_PORT` there (up to 15 min); green restarts `vpn-bot-subscription` and the
    bot. **rollback** puts back the routes and `.env`; the bot puts back its own writes when the run
    ends without success (new after-finish hook of `WizardService`).
  - **The drift detector** (`services/ip_change.py`; `IP_DRIFT_CHECK_INTERVAL`, 600 s, `0` off): at
    startup and on the interval the bot compares the address it expects (`schema_meta`
    `ip_expected_ipv4`, seeded from the override / `.env` / the host) with the WAN interface's IPv4
    and the egress (Cloudflare's `/cdn-cgi/trace`, `adapters/egress_ip.py`). A drift alerts every
    superadmin once per (expected, new) with «🌐 Запустить смену IP» — at once when both signals
    agree, on the second check otherwise; silent while an `ipchange` run is active or unreported.
  - **«🔗 Ссылки на DNS-имя»** — direct links on a name, its own confirmed step (TOTP
    `links_to_name`). Step 0 found that the existing «🔗 Host прямых ссылок» was a typed value
    checked only by DoH, and that with `XRAY_PUBLIC_HOST` = an IPv4 the fallback mode never moves
    direct links. Now only names the bot rewrites are offered (the failover set's — they also move to
    the hub —, its own A records; never the hub's origin), the impact is shown first, and the owners
    of standalone direct keys (not subscription children, not relay keys, not AWG) get «обновите
    ключ» with a button per key right away. The fallback settings' button opens this screen (the
    typed path is gone: one way).
  - **«📣 Разослать «обновите ключ»»** after a successful run (never by itself, TOTP `ipc_notice`):
    one message per owner of a standalone key whose link carries the old address.
  - **Self-check `netplan`**: dhcp4 on the WAN interface 🟢, a static address 🟡 — after a move the
    host keeps the old address and loses the network, which the bot cannot see.
  - No schema change: the state lives in `schema_meta`. Audit: `ip_drift_detected`,
    `ip_expected_accepted`, `ipchange_dns_applied`, `ipchange_verified`, `ipchange_succeeded`,
    `ipchange_dns_rolled_back`, `ipchange_notice_sent`/`_dropped`, `links_to_name`.

- **«🧙 Мастер настройки → 🌐 Сайт»: the decoy site is deployed from the bot** (docs/site.md),
  instead of a script run by hand. The site is the static tree nginx serves on 127.0.0.1:8443: the
  REALITY self-steal target, and through Hysteria2's `masquerade.type: proxy` the same site on UDP.
  The screen shows the docroot and the domain, the live version (its tree's sha256, when and by which
  run it was deployed, or that it was put there by hand), pages, files, size, the kept versions and
  whether `XRAY_SPIDER_X_POOL` names pages of the site. It has three buttons: «⬆️ Загрузить архив»
  (TOTP, then a zip / tar.gz as a document), «↩️ Откатить на предыдущую» and «📄 Список страниц».
  Each change is a run of the new wizard mode `site` (`scripts/wizard/vpn-bot-wizard-site`): the
  plan with the diff first, TOTP before the plan and before apply, then apply → verify → rollback.
  - **The root helper `scripts/vpn-bot-site`** (`OUT_OF_REPO_HELPERS` required on main,
    `INSTALL_HELPERS`; the sudoers example grants the bot exactly `status --json`) has the verbs
    `status | plan deploy|revert | apply --expect-plan | verify | commit | rollback | recover`. The
    docroot is the `root` of the nginx vhost that listens on 127.0.0.1:8443 (`/var/www/selfsteal`
    from the protocol install, `/var/www/decoy` on a host set up by hand). It must be one
    literal directory below `/var/www/` with a root-owned parent; anything else is refused. The
    nginx configuration and the certificate are only read; nginx is not reloaded.
  - **The archive is unpacked as root in isolation** (`/var/lib/vpn-bot-site/work/<run>/`, 0700),
    and every entry is checked before anything reaches the site. Refused: a symlink, a hard link, a
    device / FIFO / sparse / encrypted member, an absolute path, `..`, a backslash, a hidden name,
    a non-static file (allowed are html / css / js / images / fonts / xml / txt), more than 1000
    files, 16 MiB per file or 64 MiB unpacked (counted while reading, so a decompression bomb is
    cut off), a name twice, a missing `index.html`. One wrapping folder is unwrapped, and macOS
    junk is skipped. Files are written 0644 and directories 0755, `root:root`. The bot stages the
    document in its RuntimeDirectory; the plan takes it with `O_NOFOLLOW` only when its sha256
    starts with the run's `digest` (new parameter kind in both mode tables: 16 hex, because a
    whole sha256 is masked by every redaction).
  - **The swap is atomic.** The new tree is written next to the docroot, then
    `renameat2(RENAME_EXCHANGE)` swaps the two directories (two renames on a filesystem without
    it, and the result says so). The replaced tree is kept, the last five (`releases/`). A revert
    brings the newest kept version back and keeps the reverted one. Verify checks that the tree
    is the plan's, ALPN h2 and the domain's certificate, and that `GET /` and every page answer
    200 over HTTP/2 through nginx. Any failed step, a failed verify or a failed commit puts the
    old tree, `.env` and `state.json` back. The plan checks the self-steal **before** the change,
    and a broken certificate blocks it. An apply whose unit was killed is rolled back by the next
    run's plan (`recover`). No step touches the network, so no dead-man is armed.
  - **The spiderX pool follows the site.** While `XRAY_SPIDER_X_POOL` is in use, a deploy sets it
    to the new site's pages (`/`, `*.html`, `dir/`; at most 64), so a path the site no longer has
    leaves the pool. An empty pool stays empty. When it changed, vpn-bot-subscription and the bot
    restart to read it. After the run the bot re-lays the xray keys whose **stored** spx left the
    pool, with the pick a fresh key gets (`VpnKeyRepository.relayout_spider_x`; audit
    `site_spider_x_relayout`). The plan counts them by reading the database read-only. The
    every-start backfill is unchanged: it fills NULLs only and never overwrites.

- **«🧭 Первичная настройка»** (docs/first-setup.md): after the claim, a host with no protocol is
  offered the first setup — domain (it must resolve here) → the bot's Cloudflare token (checked
  before it is stored, the message deleted at once) → the A record through the bot's DNS when the
  name does not resolve here → the certificate (a confirmed `cert` run: adopt, else issue) → the
  protocols (VLESS REALITY + Hysteria2 by default; ONE confirmation, TOTP) → one confirmed `protocol`
  run each → `vpn-bot-ufw-apply apply` → TOTP (optional) → a self-check without red. Every step checks
  first and acts only on what is missing; the progress is a `wizard_runs` row (mode `setup`, not
  holding the lock; no schema change); after a restart it goes on where it stopped (WizardService's
  new startup hooks and finish listeners); a failed step waits for «🔁 Повторить». Also in «🧙 Мастер
  настройки». The CI job `setup-e2e` runs install.sh → claim → the first setup on ubuntu-24.04 with a
  mock Bot API and a mock Cloudflare, the network closed for root, the real nginx / xray / hysteria.
- `install.sh` installs every `required` main helper (also `vpn-bot-ufw-apply`, `vpn-bot-host-check`,
  `vpn-bot-ssh-port`): the bot sets the rest up from Telegram.
- `vpn-bot-protocol-install` uses a release file from `/var/cache/vpn-bot-protocol-install` (root
  0700) instead of a download when one is there — an offline host; the pin decides either way.
- `CLOUDFLARE_API_BASE` (https, or http on loopback): the Cloudflare API of the bot's DNS, for the CI mock.

- **Hysteria2 and SOCKS5 are installed from the bot too; a removed protocol is reinstalled**
  (docs/protocol-install.md). `vpn-bot-protocol-install` gains `hysteria2` and `socks5`, their manifests
  owned-for-owned with the uninstall's (the symmetry test and install → the real uninstall → install run
  for all three). Hysteria2: the pinned official release (`app/v2.8.2`, sha256 pinned per architecture
  AND equal to the release's `hashes.txt`), user `hysteria` with uid 992 (the `HYUID` of
  `vpnbot-hy2-warp-mark`; another uid only without WARP), user `vpn-bot` when missing (`vpnbot-hy2-auth`
  runs as it; `vpn-bot-db-perms` hands `vpn.db` to it), the units from `deploy/hysteria/` and
  `deploy/vpnbot-hy2-auth.service`, `config.yaml` = the tracked file with a new stats secret
  (`hysteria:hysteria 0600`), the self-steal for its masquerade, the pair laid out by `vpn-bot-cert`
  (the marker goes before it: the cert helper skips a reader whose module is removed). SOCKS5:
  `dante-server` held by `policy-rc.d`, `/etc/danted.conf` from `deploy/danted.conf.example` (`danted
  -V`), the WARP ordering drop-in. WARP is followed, never set up: Xray's `sendThrough` and danted's
  `external:` take the tunnel address under `WARP_PROXY_EGRESS`, Hysteria2 gets `vpnbot-hy2-warp-mark`
  enabled. A protocol with an uninstall marker shows **♻️ Переустановить**; «Включить» on it offers the
  same run, and after it the bot switches the module back on (which converges the firewall).

- **A protocol is installed from the bot** (docs/protocol-install.md). After `install.sh` the bot has no
  protocol; «⚙️ Модули протоколов» now shows one the bot can install and that is not on the server as
  «📦 <protocol>» with **📦 Установить**: a run of the new wizard mode `protocol`
  (`scripts/wizard/vpn-bot-wizard-protocol`) — the root helper's plan with every change first, TOTP, then
  apply → verify → rollback, the helper's steps shown with the progress icons. This release installs
  **Xray with the nginx self-steal**. The root helper `scripts/vpn-bot-protocol-install`
  (`OUT_OF_REPO_HELPERS` required on main, `INSTALL_HELPERS`; never granted to the bot) has
  `manifest | status | plan | apply --expect-plan | verify | rollback | commit` and a MANIFEST
  symmetric to `vpn-bot-protocol-uninstall`'s: what it owns is exactly what the uninstall removes (a test
  compares both helpers' manifests and runs install → the real uninstall → install on one fake host),
  what it shares (nginx, the decoy site, the certificate's registry, `nobody`) the uninstall never
  removes; the uninstall marker goes as the LAST step. Xray: the official release of a pinned version
  (`v25.10.15`; the zip's sha256 pinned per architecture AND equal to the release's `.dgst`), the upstream
  units with the single-config drop-ins (`deploy/xray/`), `config.json` (`nobody:vpn-bot 0640`, `nogroup`
  without the bot's group) generated from the skeleton — a fresh x25519 pair (both output formats of
  `xray x25519`), one shortId, REALITY target 127.0.0.1:8443, `serverNames` = the certificate's domain,
  the XHTTP fallback on 127.0.0.1:8001, the api inbound — serialized as the bot writes it, `xray run
  -test` before it is put in place; the bot's reconcile, the deploy's drift check and `validate_xray_ready`
  leave it byte for byte (tested). nginx: the package held by `policy-rc.d` (no `:80`), its default site
  off, `deploy/nginx/selfsteal.conf` (127.0.0.1:8443, TLS 1.3, h2) and a neutral decoy site
  (`deploy/site/default`), the pair laid out by `vpn-bot-cert deploy` (nginx is a reader of the registry).
  `XRAY_*` of `.env` written atomically by the helper (one line per key, owner and mode kept), `.env` in
  the backup first. Every step journals before it acts; a failure at any step — or a failed verify —
  rolls the host back (packages the run installed purged again). Verify: `xray run -test`, the units,
  the four listeners, `openssl s_client` with SNI = the domain (its certificate, TLS 1.3, ALPN h2), HTTP
  200 over h2. A green verify commits the install and restarts the bot (it reads `XRAY_*` at start); the
  report's process converges the firewall (`vpn-bot-ufw-apply apply`) and says so.
- **The wizard's status file may carry a mode helper's own steps** (`{"event": "steps", ...}`), rendered
  with `bot/progress.py`; a mode can register an after-success step the bot runs before the report.

- **The TLS certificate is part of the bot** (docs/certificate.md). acme.sh keeps ONE install-cert per
  domain, and a move of the host once left its reloadcmd naming only a part of the readers. The readers
  are now a REGISTRY in code — `scripts/vpn-bot-cert` (root, `OUT_OF_REPO_HELPERS` required on main,
  `INSTALL_HELPERS`): hysteria (`/etc/hysteria/{cert,key}.pem`, hysteria:hysteria 0644/0600, restart),
  nginx and the subscription endpoint (`/etc/vpn-bot/tls/{fullchain,privkey}.pem`, root:vpn-bot 0640;
  `nginx -t` + reload, try-restart), each active only while its module is installed. `vpn-bot-cert`:
  `status` (SAN, expiry, key, reloadcmd, the sha of every copy against acme.sh's, owners and modes,
  the token acme.sh renews with — fingerprints only — and the problems), `deploy` — THE reloadcmd
  acme.sh registers through `--install-cert` with no file targets: acme.sh's own pair checked with
  openssl (the key matches, not expired, the SAN covers the names), every changed file staged next to
  its target, checked again, renamed into place; a reader whose action fails (or that is not active
  after its restart) gets its OLD files back with its group, the other groups keep the new pair —,
  `issue` (DNS-01 `dns_cf` with the bot's token, Let's Encrypt; acme.sh 3.1.1 installed when missing,
  sha256-pinned), `renew --force` (acme.sh switched to the bot's token first) and `adopt` (several
  domains naming the helper: the one picked stays the bot's, the others are released). What status
  shows of the host's own configuration (a hand-made reloadcmd) is redacted; a run planned on one pair
  refuses another (`--expect-pair`); a token replaced mid-renewal is the one acme.sh's conf ends with;
  a timed-out command (and the wizard's timed-out `vpn-bot-cert`) is killed with its whole process group.
- **«🔐 Сертификат и DNS» in the setup wizard.** The screen shows the certificate, the reloadcmd, every
  reader, the token and the bot's DNS records; «🔁 Принять текущий сертификат», «🆕 Выпустить /
  перевыпустить», «🔄 Проверить продление», «📦 Разложить заново» are runs of the new wizard mode `cert`
  (`scripts/wizard/vpn-bot-wizard-cert`: a plan with the diff, TOTP, apply with a backup → verify by
  `vpn-bot-cert status` → rollback that restores the backup and acts on every reader again). New
  parameter kinds `names` / `zone` in both mode tables; the zone travels as its NAME (a 32-hex id is
  masked as a secret by every redaction) and root asks Cloudflare for its id with the token.
- **One Cloudflare token per bot, checked before it is stored** (services/dns.py). The fallback mode's
  file `/etc/vpn-bot/dns_failover/cloudflare_token` is THE token — the fallback, the bot's records and
  the certificate's DNS-01 use it. «🔑 Токен Cloudflare» (and the fallback's «🔑 Токен DNS API») delete
  the message at once, then verify the token, require the zone to be visible and readable, and create
  AND delete a TXT record `_vpn-bot-token-check.<zone>` (the proof of «Zone · DNS · Edit»); a token
  that fails a step is refused and not stored. docs/relay.md used to say «do not reuse acme.sh's
  token» — superseded.
- **The DNS records the bot owns: one list** (schema v48, `dns_records`). Every A write goes through
  `DnsService.write_a` — `proxied=false`, TTL 60, always; `upsert_a` records the ownership (purpose
  `fallback_origin` | `host`, adopted or created), `delete_a` deletes only a record the bot owns and
  created. The fallback hub's origin is a row of it (written by «🛟 Сделать hub»; the migration backfills
  an existing hub's origin as adopted); the failover set stays the switch's, not ownership.
- **The self-check's `certs` item is `vpn-bot-cert status`**: one item per problem — the copies at
  every reader equal acme.sh's, the expiry, reloadcmd = `vpn-bot-cert deploy` (the old hook yellow,
  anything else red), the cron line, a second acme.sh domain copying over the registry's files. The
  per-file check stays the fallback on a host without the helper.
- **Migrating production: adoption.** The hand-made acme.sh domain (`Le_RealFullChainPath` =
  `/etc/vpn-bot/tls/…`, reloadcmd empty / partial / the old hook) is taken AS IS: only its install-cert
  is rewritten to one reloadcmd, `vpn-bot-cert deploy`; the certificate is not reissued, and a reader
  whose copy already is acme.sh's is not restarted. `/usr/local/sbin/acme-reload.sh` stays for a host not
  adopted yet. The sudoers example grants the bot exactly `/usr/local/sbin/vpn-bot-cert status --json`.

### Security

- **TOTP in front of every server-changing superadmin action, with an inventory test**
  (bot/totp_gate.py, bot/totp_policy.py, docs/wizard.md#the-inventory). Step 0 walked every router:
  ~290 staff handlers, 72 gated. Newly behind the code: the WARP routes on / off / re-run
  (`warp_routes`), the kill-switch (`warp_killswitch`), the tunnel's config upload / replace / delete
  (`warp_config`), every change of the split list and its sources incl. `/warp_split_add|del|reload`
  (`warp_split`); the maintenance mode on / off (`maintenance`); a broadcast sent, scheduled, resumed or
  retried (`broadcast`); the moderator role (`user_role`); a block / unblock (`user_block` — a moderator,
  who has no TOTP, passes); enabling a protocol (`protocol_enable`); the All-in-One bulk run
  (`bundles_reconcile`); «Подтвердить» of the main server's SSH-port migration (`ssh_port_confirm`) and
  of a UFW dead-man change (`ufw_confirm`); the first setup's typed Cloudflare token now checks the
  elevation again. The fallback mode and the relays were already covered. Every staff handler is now
  either gated or listed in `bot/totp_policy.py` with its reason (`view:` / `step:` / `safe:`);
  `tests/test_totp_policy.py` fails on a new handler that is neither. The gate learned two cases: a
  button inside an FSM dialog keeps its dialog across the code (`keep_dialog`, the broadcast's
  «Отправить сейчас»), and a typed command asks for the code and then for the command again
  (`require_totp_message`). The seven module copies of `_still_elevated` became one `still_elevated`.
- **A relay's SSH host key is confirmed before it is pinned** (services/relays.py, docs/relay.md#the-relays-host-key-fingerprint).
  `install.sh --relay` ends with the SHA256 fingerprints of the relay's host keys
  (`SHA256:<base64> (ED25519)`, the same rule as the bot's `host_key_fingerprint`). Completing a pairing
  is two steps now: the address → one trust-on-first-use ssh with a `status` the unpaired agent refuses
  (the token is NOT sent) → the fingerprint with «✅ Совпадает» / «❌ Нет». «Совпадает» runs the hello
  pinned to that key and stores it; «Нет» cancels the pairing and keeps no key
  (`relay_pairing_host_key_rejected`). The button is bound to the key it was shown under.

### Fixed

- **«🧙 Мастер настройки → 🛰 Relay → ⬅️ Назад» opened «Протоколы и маршрутизация».** The relay
  screen has two entries since the two relay sections were merged, and the list's «Назад» was
  hard-wired to `admin:grp:infra`. The origin now rides in the buttons of the message (`~w` on every
  callback of the section, `bot/nav.py`): a middleware strips it before any filter, the section's
  keyboards put it back, a typed step keeps it in its FSM data, the TOTP gate's «▶️ Продолжить» and
  «Назад» keep it. So «Назад» from any depth (a relay's page and its steps, the codes, «🛟 Режим
  фолбэка», «🛡 Довести», «🧹 Убрать override») ends where the screen was opened; two messages opened
  from each entry keep their own way back. The wizard's «🔑 SSH-порт relay» and «🛡 Входной фильтр
  relay» open «Довести» with the wizard as its origin too. The other sections of the wizard were
  checked: each has one entry and leads back to the wizard.
- **The All-in-One card listed keys a basic subscription does not serve.** With the main server
  hidden «в базовых», a basic subscription's «Состав» still listed its direct keys («VLESS (TCP)»,
  «Hysteria2») — the card listed every child, the endpoint filtered them. ONE function now decides
  what a subscription serves (`services.key_bundles.served_children`: active children, a relay
  that is off left out, the «в базовых» filter with its fail-open, the serving order), and both the
  endpoint's render and the card use it; «Состав» says «подписка сейчас не отдаёт ни одного ключа»
  instead of standing empty. The traffic figures are unchanged (every child). «Конфиг» was
  checked: it hands out the sub-URL only.
- **«📊 Мониторинг» threw the admin out after an hour.** The server-status card's refresh loop had a
  lifetime cap (`services/auto_refresh.py`: `DEFAULT_DURATION_SECONDS = 3600`) and then put the admin
  panel over the card — meant to stop an abandoned card from editing forever. The cap is gone; the
  loop ends when the user leaves the card instead: any other button or anything sent to the bot
  (`bot/middlewares/live_refresh.py`, by the user who opened it), the message deleted or no longer
  editable, an edit Telegram refuses for good (a Bad Request other than «not modified», a blocked
  bot), the role taken away, the process stopping. «message is not modified» is no error; a 429 is
  waited out for its full `retry_after` (no 30 s clamp) and the loop goes on; a transient failure
  (network, 5xx, a failed snapshot) skips one tick. One message, one loop; the interval stays 3 s.
- **tests: «⬆️ Hysteria2» check config — a flaky substring check.** `test_hysteria_checks_its_config_on_loopback_then_swaps`
  asserted `":443" not in` the check config, whose listeners sit on random free loopback ports: on
  `127.0.0.1:44339` it failed (main's CI, run 46877822865). The live ports are now compared as numbers.
- **deploy.sh: a build that dies right at start passed the health poll.** Under `Type=simple`
  `is-active` is true at fork; NRestarts was read once, before the first crash; and with no migration
  `verify_schema_migration`'s first poll already saw the target schema — so a bot that exited a second
  after the start was `DEPLOY OK`. `bot_stay_up_window`: the bot must stay `active` with NRestarts=0 for
  `HEALTH_SETTLE` (15 s, more than the unit's `RestartSec=5`), else a rollback with its journal tail.
  Shared by the deploy and the version rollback. Found by the CI rollback drill.
- **deploy.sh: `sshd -t` / `sshd -T` without `/run/sshd`.** Only ssh.service's `RuntimeDirectory=`
  creates sshd's privilege separation directory; under socket activation (Ubuntu 24.04's `ssh.socket`) it
  is absent until the first ssh login, and every ssh candidate of Phase 1 was refused («Missing privilege
  separation directory: /run/sshd») — on a fresh VM, and on a host rebooted and deployed from the bot
  before anybody logged in. `sshd_privsep_dir` creates it as ssh.service would (root 0755), as
  `scripts/install.sh` already did. Found by the rollback drill's first CI runs.
- **backend-config-sync: REALITY `serverNames` is a list of names.** The skeleton's one
  `<REALITY_SERVER_NAME>` item now matches any non-empty list of names: a domain change's grace (two names)
  would have stopped every deploy in Phase 1 («skeleton has 1 item(s), host has 2»); `install-xray` keeps the
  live list while `XRAY_SNI` is in it (else `[XRAY_SNI]`, as before).
- **The wizard's backups never overwrite each other**: two `backup_paths` of one run within one second (a mode
  that backs up per step) wrote the same `backup-<ts>.tar.gz`; the second is `backup-<ts>~01.tar.gz` (sorted
  after it — the newest stays the last).
- **A helper's steps are shown in its order**: the status file's JSON has its keys sorted, so «🌐 Смена IP»'s
  progress listed its steps alphabetically; a `steps` event carries `order` now (the `domain` and `ipchange`
  helpers), which the bot follows.
- **`install.sh` never leaves a checkout others can write.** A default ACL on the parent directory
  (the GitHub ubuntu-24.04 image ships `/opt` with `default:other::rwx`) overrides the umask: every
  file git wrote into `/opt/vpn-service` was 0666 — code root runs, open to any local user. The
  installer now makes `APP_DIR` itself, drops an inherited ACL (`setfacl -b -k`; without `setfacl`
  it refuses), and refuses a checkout with a group/other-writable path. Found by `setup-e2e`
  (`vpn-bot-protocol-install` refused the template as 0666).
- `vpn-bot-cert` no longer fails a deploy on a stopped nginx: a reader whose action is `reload` and
  whose unit is not running (nginx installed but disabled — an image that ships it so, a host before
  its first protocol) still gets the pair and its `nginx -t`, and no `systemctl reload` (systemd
  refuses it; the pair is read when nginx starts). Found by `setup-e2e`: the first setup's certificate
  step was rolled back on a host with such an nginx.
- `hy2_auth` (vpnbot-hy2-auth.service) comes up when it cannot read `.env`: on an install.sh host the file is
  root:root 0600 and the endpoint runs as vpn-bot, so python-dotenv's PermissionError killed it at
  start (Hysteria2 installed from the bot was rolled back: no /healthz). The unit's `EnvironmentFile=`,
  read by systemd as root, already sets what it needs (DB_PATH, HYSTERIA2_AUTH_LISTEN). Found by the first
  setup's end-to-end job (W2c, `setup-e2e`).
- **The proxies through the hub are reconciled, not only switched** (docs/relay.md#the-proxies-through-the-hub,
  docs/proxy.md). The hub got SOCKS5_PORT/MTPROTO_PORT only at the moment the mode was switched (or the
  module toggled); a mode switched on BEFORE v3.3.0 was installed — prod: on since 2026-11-18, hub he2 —
  never saw that event, so the hub never forwarded the port and «Прокси» kept handing out main's banned
  IPv4 with port 31337 while the mode was on. Now `FallbackService.reconcile_proxies` brings the hub's
  proxy ports to what the mode wants:
  - **when**: at startup (right after `refresh_state()`), on every pass of the fallback's health loop
    and when the «🛟 Режим фолбэка» screen opens — in the background, one at a time; the switch's lock
    is held only to plan and to record, never across the agent calls, so neither the start, nor the
    health pass, nor a switch (the automatic one above all) waits for an agent's `apply`; the screen
    waits 10 s at most;
  - **what**: the mode on — a missing proxy port is added through the agent's `apply` (whose own check
    proves main:<port>), the proxy then shows the hub's IPv4 and «📣 Разослать» is offered; the mode
    off — a proxy port left on the hub is taken off. Only the proxy ports change: the hub's other TCP
    ports (443/2096 among them), its UDP ports and its upstream are sent back exactly as they are; a
    hub whose set lacks a VPN port is not touched (the button says why); a live forward that differs
    from the bot's copy (changed on the hub by hand) is not overwritten;
  - **a failure**: a failed `apply` is repeated at most once an hour per port (only the port the
    agent's check names waits); the superadmins get ONE message per (port, error), with the agent's
    error. Nothing sent — the hub not answering its `status`, «relay busy», a plan a switch made
    stale — is neither backed off nor told;
  - **«🔍 Проверить»** says ⚠️ «режим включён, но hub не форвардит SOCKS5:31337» (with the last error)
    and offers **«🔁 Довести прокси до hub»** (TOTP, `fallback_proxy_reconcile`; also on the mode's
    screen while a proxy is still direct) — fixed from the bot, no CLI, and never by switching the
    SOCKS5 module off and on (that deletes every SOCKS5 access).
- **The SOCKS5 card no longer shows a «Telegram:» value** that read as a Telegram key of its own and got
  mistaken for MTProto (off on prod for months): the `t.me/socks` link is a tap-to-add link,
  «➕ Добавить прокси в Telegram» / «➕ Add the proxy to Telegram», outside any `<code>` block. With
  MTProto off, «Прокси» no longer shows an MTProto access left active from before (nor its `t.me/proxy`
  links), and the «📣 Разослать» broadcast never names a proxy that is off.

## [3.3.0](https://github.com/Egor051/vpnbot/releases/tag/v3.3.0) — 2026-11-19

### Added

- **A foreign sshd override on a relay is shown and can be removed from the bot
  (docs/relay.md#a-foreign-sshd-override).** he2 (the hub), updating to v3.2.2: a hoster's «password
  reset» had dropped `/etc/ssh/sshd_config.d/00-password-login.conf` (PasswordAuthentication yes,
  PermitRootLogin yes); sorted before the repo's `00-vpnrelay-keyonly.conf` it won, and
  `vpn-bot-host-check --pre-install` stopped the deploy in Phase 1 — rightly — while the bot showed only
  «2 fatal finding(s)». Now the update's result lists the findings — the key, file:line, what beat what
  — from agent 5's structured `findings` (the DEPLOY VERDICT block reads the deploy's `FAIL BEATEN …`
  rows) and, for an older agent, from deploy.sh's own refusal line, which now carries them
  (`hc_fatal_brief`: «… — nothing was changed. Fatal: BEATEN sshd passwordauthentication: …»). For a file
  directly in `sshd_config.d` that the repo does not install and that beats a repo login key the result
  offers **«🧹 Убрать чужой override»**: agent 5's new whitelisted `sshd-override-off path=<file>` (the
  same pattern in the agent's WHITELIST and the bot's `_REQUEST`) moves ONE file — only one a fresh host
  check run names, only while root's authorized_keys holds a key without `command=` («add your own key,
  or you will lose your way in») — to `/root/attic/<name>.<epoch>`, runs `sshd -t`, reloads ssh, checks
  `sshd -T`, and puts it back on any failure. An agent older than 5 gets the one-time fix by hand
  instead (the update that would bring the new agent is the very deploy the file stops).
- **The same check is step 0 of «🛡 Довести до нормы»** (`sshd-check`, then `sshd-override-off` per file),
  and **a file that comes back is told again**: agent 5's `status` carries `sshd_drift` (`sshd -T`
  against the repo, every call) and `sshd_overrides` (the host check's `last.json`, its timer runs
  daily and after boot); `services/relay_sshd_override.py` tells the superadmins once per file and
  mtime, with the button — a repeated «password reset» is a new mtime; a drift alone asks
  `sshd-check` at most hourly.
- **Agent 5**: `sshd-check`, `sshd-override-off`, `update-log` (the end of the update's deploy log —
  the «📄 Лог» button), the deploy log's path in `update.json`'s progress.
- **SOCKS5 (and MTProto) through the hub in the fallback mode** (docs/proxy.md,
  docs/relay.md#the-proxies-through-the-hub). While the mode is on and the hub forwards the module's port, the «Прокси» section
  and every link — `socks5://`, the new `https://t.me/socks?…`, MTProto's `t.me/proxy`, host:port,
  the stats — carry the hub's IPv4 instead of SOCKS5_HOST (main's IPv4, banned at the border); the
  port and the credentials stay. ONE source: `ProxyEndpoints` (services/proxy_endpoint.py); the stored
  payload is rewritten with the address «now» on every show. The switch adds SOCKS5_PORT/tcp (and
  MTPROTO_PORT) to the hub's TCP set with the same agent `apply` as 443/2096 — at the switch, not with
  the hub's role, so a danted outage outside the mode never looks like a dead hub — and takes it off
  when the mode or the module goes off; a port that cannot be forwarded never blocks the VPN switch.
  «🔍 Проверить» shows the proxy as a row of its own (a dead main:SOCKS5_PORT is a clear ⚠️ refusal of
  the proxy, not of 443/2096). Only TCP CONNECT works through the hub (documented). After a switch that
  moved a proxy the mode's screen offers **«📣 Разослать пользователям с прокси новую ссылку»** — never
  sent by itself: the number of recipients, the text, TOTP, the regular announcements.

### Changed

- **«⬆️ Обновить бота» and «⬆️ Обновить агент»: one message, one confirmation.** The button edits THAT
  message into the plan (the steps ⚪, «✅ Подтвердить» / «✖️ Отмена») — no stale button left under it,
  no second message; with TOTP the code prompt is in the same message and the code IS the confirmation
  (`require_totp_in_place`, a resume registry in bot/totp_gate.py). The wizard's update run starts
  confirmed: its plan goes on to apply by itself (also across a restart), no «✅ Применить» after it.
  While a run moves the keyboard is only «📄 Лог»; at the end the result with «📄 Лог» and «⬅️ Назад».
  «Состояние:» follows the facts — «⏳ выполняется (шаг: тесты)» from the first step marker on, then
  «✅ готово» / «❌ ошибка» (run #6 showed «📝 план» under ✅✅🔄). A second press while a run is active
  answers «уже идёт, запуск #N» and changes nothing.

### Fixed

- **«Шаг деплоя: неизвестен» for a stop before any change.** An agent older than the markers (he2 on
  v3.2.0) forwarded «… (exit 1): host invariants: 2 fatal finding(s) — nothing was changed» without the
  `[deploy:result failed step=checks reason=checks]` line. The «result text → step» table (`TEXT_STEPS`,
  services/deploy_result.py) now maps deploy.sh's own words to the step and reason it dies with, and a
  test walks EVERY «nothing was changed» of deploy.sh against it.

## [3.2.2](https://github.com/Egor051/vpnbot/releases/tag/v3.2.2) — 2026-11-19

### Fixed

- **A flaky progress test no longer blocks a relay's deploy, and the race it caught is fixed in the
  bot (docs/relay.md#progress-of-обновить-агент).** he2 (one vCPU), v3.2.1: Phase 1 stopped on
  `tests/test_relay_unified.py::test_update_shows_the_plan_first_then_runs_with_progress` (1 failed,
  5808 passed) — `🔄 тесты — 2802/5604` on the final card, 7 ✅ instead of 8; ru1 passed the same
  tag. Reproduced: pinned with three busy loops to one core, 9 of 20 runs failed. The cause was not
  only the test: an `update-status` poll still in flight when the update ended answered «running»
  AFTER the final ✅ were set and put «🔄 тесты» back (and the result waited for that poll). Now the
  poller (`UpdatePoller`) stops before the result sets the final states, drops a late answer, and
  the result is drawn without waiting for it. Every wait of a progress message — the edit throttle,
  the animation tick, the poller — goes through an injectable `bot.progress.Timer` (`now` + `wait`);
  the tests run on a fake one that moves only when told (`tests/fake_timer.py`, an autouse fixture),
  so the update test, `tests/test_progress.py` and the bundle reporter's throttle test take explicit
  steps on events instead of `asyncio.sleep(0.01/0.05)` and real 3-second intervals; the relay
  tests that parked a call with `sleep(0.05)` (a long agent call, a late status, a pairing cancel)
  wait on an event the call sets. After the fix: 50 runs in a row green under the same load; a new
  test forces the late answer and fails on the old code.
- **An update through an agent without `update-status` (before v3.2.1) shows one line, not a frozen
  list, and its failure lands on the right step.** he2 on agent v3.2.0, bot v3.2.1: every step stayed
  ⚪ with only the stars moving, and ❌ was put on «проверки перед деплоем» although pytest had failed
  («Phase 1 gate: pytest failed on tag v3.2.1»). Such an agent (its AGENT_VERSION from the last
  status, or its «not an agent command» to the first poll) now gets ONE line «агент v3.2.0 — прогресс
  по шагам появится после этого обновления» with the activity line and no more polls. The failing
  step is the result's `step`; else a `[deploy:result failed step=…]` line in its text; else the
  reason its text tells through ONE table (`REASON_STEPS`, services/deploy_result.py — the inverse of
  deploy.sh's `deploy_fail_reason`, which a test runs for every step against it; `TEXT_REASONS` reads
  the text the way the DEPLOY VERDICT block does): `Phase 1 gate: pytest failed` → «тесты», a
  rollback → «проверка после рестарта». Nothing tells it → no ❌ on any step and «шаг неизвестен» —
  never a guess onto the first step (`ProgressMessage.fail_at`).

### Added

- **Phase 1 re-runs ONLY the failed tests, once (docs/deployment.md#flaky-tests-in-phase-1).** A pytest
  run that failed with exit 1 and at most 5 failures runs exactly those node ids again (a 10-line
  plugin records them: the cache stays off, so `--lf` is out). Green → the deploy goes on with a loud
  `WARN` «flaky: <node ids>», the same block in DEPLOY OK and `[deploy:warn flaky_tests]`, which the
  bot shows with the result (`deploy_warnings`, «НЕСТАБИЛЬНЫЕ ТЕСТЫ»). Red → it stops as before; more
  than 5 failures is no flake and is not re-run. `[deploy:tests total=N]` is reprinted with the re-run
  added.
- **«Довести relay до нормы»: SSH off 22 and the input filter on for a relay the bot added
  (docs/relay.md#bringing-a-relay-to-the-defaults).** `install.sh` writes a new relay `SSH_PORT=<the
  port sshd has>` and `RELAY_INPUT_FILTER=off` (so the first deploy cannot cut the bot off), and
  nothing moved them on: he2, the hub, still ran SSH on 22 with no input filter. After a pairing — and
  for an existing relay from a kept status or when its card is opened — the superadmins get ONE bold
  message «relay X: SSH на 22, входной фильтр выключен — довести до нормы?» with «🛡 Довести до нормы»
  / «Позже» (once per pairing; «Позже» remembered in `schema_meta`). «Довести» (TOTP `relay_harden`;
  the plan ⚪, then the progress) runs `RelayService.harden`: (1) the input filter — the new agent
  request `input-filter on` applies it from a STAGED `.env` (the live one says `on` only once the
  filter is confirmed), `input-confirm` from a NEW ssh session of the bot (through the hub's jump for
  a relay behind it), `input-filter on` again commits; rolled back with `input-filter off`, or by the
  dead-man when the relay cannot be reached; (2) SSH — `ssh-port-set port=54321` and the finish ON
  54321 (the existing two-phase migration); 54321 not answering → `ssh-port-set port=22`. The filter
  goes first: the bigger protection and the self-healing step, so a port move that cannot finish
  leaves the relay filtered on 22. The relay's card has a warning line and the button until it is
  done; the wizard's «🔑 SSH-порт relay» and the new «🛡 Входной фильтр relay» lead back to it. An
  agent too old for it is told «сначала обновите агент».
- **Agent v4: `input-filter on|off`** (scripts/vpn-relay-agent, the bot's `_REQUEST` in step; pinned
  by tests/test_relay_jump.py).

## [3.2.1](https://github.com/Egor051/vpnbot/releases/tag/v3.2.1) — 2026-11-18

### Fixed

- **A relay whose upstream did not answer BEFORE the deploy no longer rolls the deploy back
  (docs/relay.md#what-scriptsredeploysh-does-on-a-relay).** ru1, v3.2.0: the main server is blocked on the
  relay's path (TSPU); Phase 1's `vpn-relay-apply check` of the live relay already exited 13 (TCP/TLS to
  upstream:443 timed out), the deploy printed «fix that first», went into Phase 2, got the same 13 in the
  verify and rolled back — a failure no deploy can cause or fix. The verify now reads the check's FAIL lines
  (`check` exits with its FIRST failure only — the agent's `only_input_filter_failures` rule) and classifies
  them (`upstream`, `input`, `table`, `forward`, `conntrack`, `other`): when the exit is 13/14, every FAIL
  line is the upstream probe's and every such failure (`TCP connect <ip>:<port>` / `TLS handshake <ip>:443
  sni=<name>`) was already among Phase 1's, the deploy is **DEPLOY OK** with a `WARN` «upstream unreachable
  before and after (pre-existing)», the verify line says so and `[deploy:warn upstream_preexisting]` carries
  it to the bot. A new failure, a failure of the tables / sysctls / input filter, or an upstream address or
  port Phase 1 did not see (a target or port the deploy changed) rolls back as before (`reason=upstream` when
  it is the upstream's). Phase 1's texts for exit 13/14 no longer promise a rollback.
- **A fresh relay without `ensurepip` no longer stops in Phase 1 (docs/deployment.md#ensurepip).** he1
  (Ubuntu 24.04): «ensurepip is not available … apt install python3.12-venv». `install.sh --relay` never
  installed `python3-venv` (its relay list was `git ca-certificates curl nftables`; only the main server's
  mode had it). `deploy.sh` now checks `python3 -m ensurepip --version` before building the test venv and
  installs `python3.X-venv` for the `python3` it found (`apt-get -y`, noninteractive, one `apt-get update`
  and a retry), or stops right there with the command to run (`reason=no_venv`) before anything changed;
  `install.sh --relay` installs `python3-venv`.
- **An update from the bot shows why it failed (docs/deployment.md#step-and-result-markers).** «⬆️ Обновить
  агент» of a relay said «Relay отказал: <the last 3 lines, cut at 300 characters>» and «⬆️ Обновить бота»
  «no ROLLBACK REPORT … read the run log». `deploy.sh` now prints machine-readable markers — `[deploy:step
  i/n name]` (preflight, fetch, tests, checks, backup, install, restart, verify), `[deploy:skip …]`,
  `[deploy:warn code] …`, and on every way out `[deploy:result ok|noop]` or `[deploy:result failed
  step=<step> reason=<class>]` (`busy`, `fetch`, `preflight`, `no_venv`, `tests`, `checks`, `upstream`,
  `rolled_back`, `failed`; a die, an errexit through the EXIT trap, both rollbacks). The relay agent's
  `update` and the wizard's `update` read them with ONE classifier (the DEPLOY VERDICT block both carry
  verbatim; text heuristics for a `deploy.sh` that predates the markers, `timeout` for a deploy that
  outlived the wait) and hand the bot `reason`, `step`, `excerpt` (the rollback's reason, `FAIL` lines,
  failed tests and pytest's summary, apt's hint), `log` and `warnings`; a failed `update` answers with that
  whole result (`Failed(extra=)`), and the bot renders the cause in plain words, the step, those lines and
  the log path (`RelayUpdateFailed`, `bot/deploy_views.py`, new `services/deploy_result.py` validating what
  arrives). The agent decodes the deploy's output with `errors="replace"` (a non-UTF-8 byte crashed
  `update`, and the bot showed the stale «deploying vX» line as the cause) and an update unit that ended
  without a verdict says so.
- **The bot's update path and `redeploy.sh` hand Phase 1 the same environment.** Reproduced by code: the
  only input `deploy.sh` gets differently on the two paths is `DEPLOY_REF=<tag>` — the agent's `update`
  sets it, an operator's `sudo bash scripts/redeploy.sh` does not — and with it `DEPLOY_HANDOVER_SHA` after a
  relay's handover; both reached the Phase 1 pytest run, because `tests/conftest.py` stripped only
  `PHASE1_ONLY`, `FORCE` and the `ALLOW_*` (the host-only class of #239/#246/#318). The scrub now covers
  `DEPLOY_REF`, `DEPLOY_HANDOVER_SHA` and the new `FORCE_TESTS` / `PHASE1_STAMP` / `PHASE1_STAMP_TTL`, and
  the parity test reads case-arm assignments too.

### Added

- **The fallback mode sets itself up step by step, and «Включить» is never a dead end
  (docs/relay.md#the-screen-the-setup-включить-with-an-empty-set).** Not set up, the «🛟 Режим фолбэка» screen
  says what is missing and offers only «⚙️ Настроить фолбэк»: the token (asked, deleted, checked against the
  zone right away — `FallbackService.check_zone`), the hub among the relays with an agent outside Russia
  (`hub_candidates`, by the IP-to-ASN country — `adapters.ip_asn.lookup_country`), the origin (`origin.<zone>`,
  one tap), the failover set from `explained_candidates` — HYSTERIA2_SNI, the subscription's name, the names
  the RU relays forward to, a DNS-named XRAY_PUBLIC_HOST, each with why, all checked, one confirmation
  (`add_names`) — and the preflight with a fix button per problem. Set up, the screen shows the state, the hub
  and the names and only «Включить/Выключить режим», «Проверить», «⚙️ Настройки», «⬅️ Назад» («🔁 Повторить»
  only while a switch is partial); names, token, the IPv4s, direct host, `fallback-url` and «Автопереключение»
  moved to «⚙️ Настройки»; «Обновить» is gone (redrawn on open and after every action). «Включить» with an
  empty set opens the checked candidates with «🛟 Включить с этими именами», which adds them and switches in the
  same action; every refusal (empty set, preflight, loop, token, hub) names the cause with the button that
  removes it (`fix_keyboard`).
- **Fallback automatics (docs/relay.md#automatics).** `services/fallback_auto.py`, a pass listener of the relay
  health loop: when every enabled edge relay with an agent is cut from main (its check exits 13/14, or neither
  its traffic nor its agent answers) while the hub is reachable, for 3 passes AND 10 minutes, the superadmins get
  ONE message with «🛟 Включить режим фолбэка» — or, with «Автопереключение» on (default off), the bot switches
  itself (`_switch` with no actor; the hub's status asked as the bot itself — `RelayService.system_status`;
  `select_hub` untouched) and always tells. One message per incident, an hour's cooldown after any switch, back
  to normal by hand only (the signal is not observable once the RU relays forward to the hub).
- **The progress of long operations in one message (`bot/progress.py`).** ⚪ waits · 🔄 runs · ✅ · ❌ · ⏭; an
  activity line of 1 → 6 stars, or «42%» for a measurable step; the plan first (all ⚪, «Подтвердить»), at most
  one edit per `PROGRESS_EDIT_INTERVAL_SECONDS` (3 s), «not modified» and 429 handled, a failing edit never
  fails the operation, the result always sent. Used by the All-in-One reconcile and the relay card's scoped run
  (steps instead of the old counter; the plan screens list them), the fallback switch (`on_progress` of
  `enable`/`disable`/`repeat`: preflight, jump line, A records N/M, resolvers), «Подтвердить» of a relay's SSH
  port move (`finish_ssh_port(on_progress=)`), «⬆️ Обновить агент» (a plan with the deploy's steps, then
  `update-status` every 10 s next to the long call — a new lock-free agent request answering update.json, where
  the agent writes `progress` every 2 s while it streams the deploy's output: `run_streaming`, `deploy_progress`
  in the shared DEPLOY VERDICT block) and «⬆️ Обновить бота» (the wizard helper streams redeploy.sh and writes
  `deploy` events; the message — its id in `wizard_runs` — is continued by the bot the deploy restarted and
  closed with the result). `deploy.sh` prints `[deploy:tests total=N]` (`pytest --collect-only`).
- **A relay's SSH port closes without a redeploy — after the bot proved the new one
  (docs/host-state.md#a-relays-migration-from-the-bot).** he1 kept ssh on 22 (root with a password) next to
  `SSH_PORT` until a manual redeploy: phase 2 of the migration waited for a proof main's probe could not give.
  The agent's `status` now carries the migration (`ssh_migration`, from `vpn-bot-ssh-port plan`); a status the
  bot keeps in phase 1 makes the SSH port monitor send every superadmin ONE bold message — «🔑 Relay X слушает
  SSH на 22 и 54321 — подтвердите закрытие 22» — with «✅ Подтвердить закрытие 22» / «Оставить 22» (once per
  migration, `schema_meta` `relay_ssh_port_alerted`; listeners on `RelayService.status_listeners`).
  «Подтвердить» (TOTP `relay_ssh_port`) calls the agent ON THE NEW PORT — directly or through the hub, the new
  port opened in the jump line next to the old — with `ssh-port-finish`; the agent refuses unless its own
  session came in on that port (`SSH_CONNECTION`), then `vpn-bot-ssh-port confirm-session` writes the proof
  (`agent`) and runs phase 2 under the deploy lock. A confirmation that does not arrive closes nothing. The
  bot's row moves to the new port (`RelayRepository.update_agent_ssh_port`), the jump line follows, the input
  filter's new set is confirmed by the next new session. «Оставить 22» holds phase 1 on the relay (`hold`: no
  deploy, timer or probe closes it) and nothing asks again; Setup wizard → «🔑 SSH-порт relay» lists every
  relay's port and migration, resumes a held one and changes the port: `ssh-port-set` writes `SSH_PORT` and runs
  the new `vpn-bot-ssh-port begin` (phase 1 as a deploy does it, without the deploy; it never stops listening on
  the port the agent's own session came in on — `--keep`; a failed `vpn-relay-apply apply` puts ssh back and
  records nothing; `.env` restored on a failure). The hold is written under the deploy lock, like `advance`; the
  port prompt's «Отмена» clears the pending input; «Подтвердить» after the timer or a deploy already finished the
  same migration is a success, so the bot still moves to the new port. New whitelisted agent requests `ssh-port-finish port= since=`, `ssh-port-keep since=`,
  `ssh-port-resume since=`, `ssh-port-set port=` — the same regex in `services/relay_ssh.py` `_REQUEST`
  (pinned by `tests/test_relay_jump.py`); agent version 3.
- **The Phase 1 stamp — a deploy right after a green `CHECK=1` skips the tests
  (docs/deployment.md#the-phase-1-stamp).** On a one-vCPU relay the pytest gate takes ~13 minutes and ran
  twice. A fully green `PHASE1_ONLY` run (tests passed, nothing a real deploy stops on reported —
  `PHASE1_WOULD_STOP` collects every report-only stop) writes `/var/lib/vpn-bot-deploy/phase1-ok` (sha,
  constraints hash, python version, role, time; atomic, root 0600); a real deploy of the same within
  `PHASE1_STAMP_TTL` (default 7200 s) skips ruff / compileall / pytest and logs which stamp it relied on
  (`[deploy:skip tests] …`). Every other Phase 1 gate still runs. `FORCE_TESTS=1` always tests;
  `PHASE1_STAMP_TTL=0` disables the stamp; a stamp not owned by the deploy's uid with mode 0600, or a
  symlink, is ignored. `redeploy.sh` forwards both knobs.

## [3.2.0](https://github.com/Egor051/vpnbot/releases/tag/v3.2.0) — 2026-11-18

### Changed

- **«В подписках» is an action on every issued subscription (docs/relay.md#in-subscriptions-an-action-on-every-subscription).**
  A new relay is now created **out of** subscriptions (`in_subscriptions=0`, through the pairing
  and `RelayService.create`; existing relays keep their value). The relay card's toggle is
  replaced by **«➕ Добавить в подписки»** / **«➖ Убрать из подписок»**: a dry run over every
  active bundle and a plan screen (subscriptions and keys affected, skipped ones with the reason),
  then — after «✅ Выполнить» (TOTP-gated like every relay change) — the flag flips and a
  background run with progress and a final report adds or deletes **only this relay's members**
  (basic: 2, extended: 5) in every active bundle. Kind, direct keys, VLESS (HTTP) and other
  relays' members are never touched; the guarantees of the All-in-One reconcile hold (rollback
  of a failed create, shared `expires_at` and VLESS fingerprint, the token unchanged, an anomalous
  bundle skipped with its reason, a re-run finishes a partial one). A disabled relay cannot be
  added. The runs share the All-in-One runner: one bulk run per process. New
  `KeyBundleService.reconcile_relay_members`; audit `key_bundle_relay_members_added` /
  `key_bundle_relay_members_removed`. The hint pointing to «All-in-One → Дополнить» after the
  toggle is gone; the old toggle button in the chat history opens the plan and changes nothing.
  `relays.in_subscriptions` keeps its `DEFAULT 1` (a default change needs a table rebuild, which
  inside bootstrap's transaction would null pending pairing codes' `relay_id`): the code writes
  the column explicitly on every insert.

### Added

- **Fallback mode (hub) — DNS failover through a relay outside Russia (docs/relay.md#fallback-mode-hub).**
  For when the TSPU drops the main server's IP at the border in both directions: a relay with an
  agent gets the role **hub** (new column `relays.role`, `'edge'|'hub'`, default `'edge'`, schema
  v46) and, in the fallback mode, every name of the **failover set** (new table `failover_names`)
  points at it; only the hub reaches the main server. The RU relays follow the A record by
  themselves (`RELAY_UPSTREAM_HOST` + `vpn-relay-resolve.timer`) — no connection from the main
  server to them is needed. New screen **🛰 Relay → 🛟 Режим фолбэка** and «🛟 Сделать hub» /
  «Снять роль hub» on the relay card (TOTP-gated, four new dangerous actions).
  - **Hub role:** the bot creates/corrects the **origin** record (always the main server's IPv4,
    never in the set) through the DNS API, waits for DoH to agree, re-points the hub with the agent
    (`apply target=<origin> tcp=XRAY_PUBLIC_PORT,SUBSCRIPTION_PUBLIC_PORT udp=HYSTERIA2_PORT`, its
    check proving the hub reaches the main server on each port) and checks the loop. One hub for
    now; `services.relay.select_hub` is the seam of a future balancer. A hub cannot be deleted,
    detached or re-pointed from its card, and loses its role only when no name points at it.
  - **DNS switch:** Cloudflare API adapter (`adapters/cloudflare_dns.py`: A records with
    `proxied=false`, TTL 60; DoH checks, never the system resolver). «Включить»: preflight (one
    enabled hub, its agent answers, it reaches the main server by its own check with only
    input-filter failures tolerated, no loop — by the DNS record, DoH and the upstream name and
    ports the hub reports now — one non-proxied A record per name pointing at main or the hub, the token
    active) → writes → DoH verification → a per-name report. «Выключить» writes main back.
    The asked mode and each name's last write are persistent: a partial switch is shown name by
    name and «🔁 Повторить» finishes it. Everything audited (`relay_hub_*`, `failover_*`).
  - **The DNS API token** (Cloudflare API token with «Zone · DNS · Edit» only; not acme.sh's) is
    entered in the panel only: the message is deleted at once, the token is verified, stored in
    `/etc/vpn-bot/dns_failover/cloudflare_token` (0600, the relay key's / TOTP key's checks) and
    masked by value in logs and the audit (`utils.redact.register_secret`); the audit keeps a
    fingerprint. The non-root example unit gets `ReadWritePaths=-/etc/vpn-bot/dns_failover`.
  - **Direct links' host:** optional DNS name instead of `XRAY_PUBLIC_HOST` / `HYSTERIA2_HOST` for
    every new render (bot and subscriptions; `schema_meta`, empty = as before); the screen counts
    single direct keys already imported with the IPv4 (they do not move).
  - **`fallback-url`** header in subscriptions (`https://<hub host>:<SUBSCRIPTION_PUBLIC_PORT>/sub/<token>`,
    off by default; Happ with a Provider ID only).
  - **Subscription endpoint:** requests from a hub's source IPs are rate-limited per token hash
    (still before the token lookup, nothing token-shaped logged; the hubs' networks cached for
    30 s with a single-flight refresh). **`POST /relay/ssh-probe` answers 404 to any caller inside
    a hub's source IPs** — a hub masquerades, so the main server would dial the hub's SSH ports and
    confirm somebody else's filter.
  - **Health:** in the fallback mode a relay behind the hub whose hairpin fails is
    «🛟 за hub» — no alert into it or from it back to ok (leaving it for down still alerts); its agent is asked through the hub (below). Anomaly detection loses the IP signal
    while the mode is on (documented).

- **Managing the RU relays through the hub (docs/relay.md#managing-the-ru-relays-through-the-hub).**
  The TSPU cuts SSH from the main server to the RU relays too; the bot now reaches their agents
  THROUGH the hub — for a relay with **«🛟 Через hub»** on its card (new column `relays.via_hub`,
  default 0, schema v47) always, and for every relay but a hub automatically while the fallback
  mode is on. A hub is always reached directly; a relay behind the hub with no hub is refused with
  a clear message.
  - **The ssh:** one `ssh` whose `ProxyCommand` is a second, fully pinned `ssh` (`-F /dev/null`, the
    same option set, the hub's own alias and pinned host key, `StrictHostKeyChecking=yes` always,
    `-W <relay>:<port>` only, run in `/bin/sh`); the relay's hop is unchanged (the agent key, its
    alias and pin). Not `-J` (its jump ssh cannot be pinned). A target outside the hub's list is
    refused before any process starts; the hub's refusals are named (permitopen / cannot connect).
  - **A separate jump key**, `/etc/vpn-bot/relay_ssh/id_ed25519_jump` (the agent key's storage
    model; `jump_key_store`). The agent key's line on a relay stays
    `restrict,command="vpn-relay-agent"` — never a jump.
  - **The hub's line:** new agent requests `jump key=<ed25519 blob> open=<host>:<port>[,…]` and
    `jump-off` keep ONE authorized_keys line
    `restrict,port-forwarding,permitopen="<ssh_host>:<ssh_port>"[,…],command="/bin/false" … vpn-bot-relay-jump`
    — exactly the relays with an agent behind the hub. `permitopen` limits only local forwarding,
    so every relay's sshd now forwards **local TCP only** (new repo-managed
    `/etc/ssh/sshd_config.d/00-vpnrelay-forwarding.conf`: `AllowTcpForwarding local`,
    `AllowStreamLocalForwarding no` — no `-R` on a relay, for anyone) and the hub's agent refuses
    `jump` until `sshd -T` shows it. Values validated (the same regex in
    `services/relay_ssh.py` `_REQUEST` and the agent's whitelist, max request 4096 characters,
    at most 32 relays), a key with another line refused, every other line byte-identical,
    `uninstall` removes it. The bot rewrites it when the set changes (the flag, the mode, the hub
    role, a pairing, a detach, a delete) and before the first call through the hub; a refused
    forward rewrites it once. `status` reports it (`jump`).
  - **Pairing during the ban** says `hello` through the hub (the address opened for the pairing,
    closed again if it fails); the relay's own `vpn-relay-apply check`, asked through the hub,
    stands in for the outside checks the main server cannot make.
  - **The input filter:** new agent request **`input-confirm`** runs `vpn-relay-apply input-confirm`
    as a direct child — the bot's session (a NEW ssh session on the relay) is the proof that check
    wants. The bot sends it when `status` (new field `input_status`) reports `PENDING CONFIRM`:
    after «Обновить агент», in the health loop, and on **«🛡 Подтвердить входной фильтр»** on the
    card — main's probe is not needed. `vpn-relay-apply input-status` names why main's probe could
    not confirm in plain words (main not reachable from the relay, the connection cut, a 404 that
    covers a request through the hub, no result for this set) and the way that is left; DEPLOY OK
    says the bot confirms by itself.
  - **Health:** a relay «🛟 за hub» still has its agent asked (through the hub); no alerts change.
  - Audit: `relay_via_hub_changed`, `relay_hub_jump_synced`, `relay_hub_jump_removed`,
    `relay_input_confirmed`. `ShellRunner.run` takes an optional `env`.

- **Server visibility in basic subscriptions (docs/subscription.md#server-visibility-in-basic-subscriptions).**
  «👁 В базовых: да/нет» on a relay's card (new column `relays.basic_visible`, default 1, schema
  v45) and «👁 Основной сервер в базовых: да/нет» on the relay list (the `basic_visible_main` key
  of `schema_meta`, no `.env`) hide that server's children from **basic** subscriptions at render
  time only: keys and Xray are untouched, the switch is instant and reversible, extended
  subscriptions are unaffected. A switch that would leave basic subscriptions with no visible
  server (counting enabled relays «в подписках») is refused with an explanation; if it happens
  anyway (a relay switched off or deleted — never refused), the endpoint serves the basic
  subscription unfiltered with a WARNING (fail-open) and the relay list says so. Audit
  `relay_main_basic_visibility_changed`.

## [3.1.1](https://github.com/Egor051/vpnbot/releases/tag/v3.1.1) — 2026-11-17

### Changed

- **A relay has ONE update engine: `scripts/deploy.sh`, following releases (docs/relay.md#which-revision-a-relay-deploys).**
  The relay agent's `update` used to check the newest `v*` tag out itself and run
  `install.sh --relay-update` (helpers and units only: no host files, no deploy backup, no host
  invariants), while `redeploy.sh` put the relay on `main` — two sources of truth for the ref
  and for what gets applied. Now `deploy.sh` in the relay role deploys the newest release tag by
  default (`vMAJOR.MINOR[.PATCH[.BUILD]]`; `v.3.1.0`, pre-releases are not releases — the same
  rule as the agent, `tests/test_relay_release_tag.py` runs both), or `DEPLOY_REF=<tag|main|sha>`
  (forwarded by `redeploy.sh`); only forward: a checkout already at or ahead of the target is a
  no-op ("ahead of latest release; DEPLOY_REF=main to follow main"), one on another line of
  history is refused before any change. The tree goes to the target **detached**, a rollback
  brings `PREV_SHA` back detached, and the target's own `deploy.sh` runs the deploy (handover).
  The agent's `update` picks the release and runs `redeploy.sh` with `DEPLOY_REF=<tag>`
  (`update.json` keeps its states and fields, plus `log`). From the installer path the deploy
  took over: a running `vpn-relay` is **reloaded** (no moment without DNAT) and exactly one DNAT
  per forwarded port in the whole ruleset is verified; every relay helper (the agent too) is
  backed up and restored by a rollback. `install.sh --relay-update` is retired (it refuses with
  the one command that moves an old relay over). The main server is unchanged and refuses a
  `DEPLOY_REF` other than `main`. `/etc/vpn-relay/install.json`'s `ref` is documented as the
  install's ref (never kept current).
- **Config backups are pruned in the source.** Xray: `XrayConfigAdapter` now keeps the newest
  `XRAY_CONFIG_BACKUP_KEEP` (new, default 10, 1–500) of its own `config.json.<stamp>.<ns>.<token>.bak`,
  pruned after each change that was installed **and** applied. Only names matching that exact
  template are deleted — an operator's own `config.json.*.bak` and the privileged helper's
  `config.json.<ns>.bak` stay; a cleanup error is a WARNING, never a failed key operation; a
  failed change prunes nothing; a change that turns out to be a no-op (the startup label
  reconcile on every boot, a shortId already present, a duplicate client) writes no backup at
  all. Before, Xray shared `CONFIG_BACKUP_KEEP_LAST` (20) with the other
  backends, pruned *before* the change by the loose glob `config.json.*.bak`, and an error there
  failed the change. AmneziaWG and the rest keep `CONFIG_BACKUP_KEEP_LAST` as before. Hysteria2:
  `deploy/hysteria/install-config.sh` keeps the newest `HYSTERIA_CONFIG_BACKUP_KEEP` (default 3)
  of its own `config.yaml.bak.<YYYYmmddTHHMMSS>` after a successful install.
- **The root helpers prune their own backups too (deploy/helpers/README.md#backup-retention).** In the
  helper model (`PRIVILEGE_HELPERS_ENABLED=true`), `vpn-bot-xray-apply`, `vpn-bot-awg-apply` and
  `vpn-bot-mtproxy-apply` copy every file they replace to `<name>.<time_ns>.bak`, and nothing ever
  deleted those copies (each `awg0.conf` copy holds the AWG `[Interface] PrivateKey`). Now each helper
  keeps the newest 10 per target (`config.json`, `awg0.conf`, `managed-secrets.json`, `mtproxy.env`).
  10 is a fixed constant, because the helpers read no `.env`; it matches the `XRAY_CONFIG_BACKUP_KEEP`
  default. Pruning runs only after an apply that succeeded, never on the rollback path. It deletes only
  regular files whose whole name is `<name>.<19 digits>.bak`: never a symlink, never the bot's
  `<name>.<stamp>.<ns>.<token>.bak`, never an operator's `*.bak` (`$(date +%s)` and `%Y%m%d` stamps
  included). A pruning error is a warning on stderr; the exit code stays `0`. Installed helpers pick
  this up when `deploy/setup-nonroot-helper-mode.sh` is rerun; the deploy does not refresh them.

### Added

- **Host hygiene by the deploy (docs/host-state.md#host-hygiene).** New `MANAGED_HOST_FILES`
  class `masked`: `/etc/systemd/system/<unit>` must be the symlink to `/dev/null` that
  `systemctl mask` writes. Phase 1 stops when anything else sits there; Phase 2 creates it,
  daemon-reloads and stops the unit if it ran; the rollback removes it and starts the unit
  again if it ran; `vpn-bot-host-check` requires `LoadState=masked` and the unit not running
  (MISMATCH / BEATEN otherwise). Masked on both roles: `ModemManager.service`,
  `udisks2.service`; on main also `snapd.socket`, `snapd.service`, `snapd.seeded.service`
  (nothing in the repo uses a snap) — mask, never purge. Retired on both roles (class `absent`):
  `/etc/apt/sources.list.d/ookla_speedtest-cli.list`, packagecloud's broken speedtest-cli
  source that made every `apt update` end in `E:`.

### Fixed

- **Deploy: merged local branches are judged by `origin/main`, not by a stale upstream, and a
  detached HEAD is not a branch (docs/operations.md#pre-deploy-checklist).** Measured on
  2026-11-16/17. On a relay (always detached now) `git branch --merged origin/main` also printed
  `(HEAD detached at 4962f71)`, and `delete_merged_branches` tried to delete it — a `WARN` on every
  relay deploy. On the main server 10 of 13 merged branches stayed: `git branch -d` checks a
  branch against its upstream, and the deploy fetches only `main`, so `origin/<b>` is a stale
  remote-tracking ref the local branch was ahead of (by up to 149 commits — an old deploy did
  `reset --hard` on the current branch): "not deleting branch '<b>' that is not yet merged to
  'refs/remotes/origin/<b>', even though it is merged to HEAD". Now the candidates come from
  `git for-each-ref --merged origin/main refs/heads/` (branches only, each with its sha); right
  before each deletion `git merge-base --is-ancestor <sha> origin/main`, then
  `git update-ref -d refs/heads/<b> <sha>` (refused when the branch moved since the listing) and
  `git config --remove-section branch.<b>`. A branch with a commit `origin/main` lacks is never
  touched. update-ref has none of `branch -d`'s "in use" checks, so the deploy makes them: a
  branch checked out in another worktree, or under a rebase or bisect in any worktree (which
  shows as detached), is kept, and so is a symbolic branch ref (update-ref would follow it and
  delete its target — `refs/heads/alias -> main` would take `main`; `--no-deref` as well). Every
  refusal is a `WARN`, never a failure. The log line keeps its shape,
  `merged branch: Deleted branch <b> (was <sha>)`, now with the full sha.
- **The provider image's two files no longer show up as "host files nothing accounts for"
  (docs/host-state.md#files-nothing-accounts-for).** `/etc/ssh/sshd_config.d/60-cloudimg-settings.conf`
  (one line, `PasswordAuthentication no` — the repo's own policy, and our `00-*` are read first)
  and `/etc/sysctl.d/99-cloudimg-ipv6.conf` (`use_tempaddr = 0` for `all`/`default`; changes
  nothing on a host without IPv6) are written by the cloud image build and owned by no package
  (`dpkg -S` finds nothing), so Phase 1 warned about them on every deploy of both roles. Both are
  in `deploy/host/known-unmanaged.list` as `provider`, like `/etc/netplan/*`, and in the tables
  of docs/host-state.md.
- **`scripts/redeploy.sh` always runs as `origin/main`'s copy (docs/operations.md#which-copy-of-redeploysh-runs).**
  It took `deploy.sh` from `origin/main` but ran itself from the working tree, so on a checkout
  behind `origin/main` an older wrapper ran, and names added to `DEPLOY_ENV_PASSTHROUGH` since
  were dropped without a word. Only an unknown `ALLOW_*` was refused. Measured on a relay on
  2026-11-16: checkout at `1a87f67`, `sudo DEPLOY_REF=main bash scripts/redeploy.sh` printed
  `deploy.sh env: <none>`, while `CHECK=1` reached `deploy.sh` (`PHASE1_ONLY=1`). Now, right after
  the fetch, the wrapper compares its own file byte for byte with
  `git show origin/main:scripts/redeploy.sh`. When they differ, it writes that copy to a `mktemp`
  file (0700), prints `redeploy: re-exec from origin/main (<sha>)` and `exec`s it with the same
  arguments and environment. `REDEPLOY_REEXEC=1` stops the second run from re-executing again,
  and that run deletes its temp file as it starts. When `origin/main`'s copy cannot be used (no
  such path, `git show` fails, empty, does not parse), the wrapper prints a `WARN` and goes on with
  the current copy. Nothing else changes: the `ALLOW_*` refusal, `CHECK` → `PHASE1_ONLY`, `FORCE`,
  `DEPLOY_ENV_PASSTHROUGH` forwarding and the `deploy.sh` extraction. A checkout from before this
  change has no re-exec yet: run `origin/main`'s copy by hand once (docs/relay.md has the
  commands for the relay at `1a87f67`). `tests/test_redeploy_reexec.py` covers it.
- **The hy2-auth unit is installed by the deploy, under its live name (docs/hysteria.md#auth-unit-name-one-name-installed-by-the-deploy).**
  The repo shipped `deploy/vpn-bot-hy2-auth.service` while the hosts run `vpnbot-hy2-auth`
  (#222), so every DEPLOY OK said `units skipped: vpn-bot-hy2-auth.service` and nothing compared
  the live file — which went without `LimitNOFILE=65536`. Now ONE name, `vpnbot-hy2-auth`: the
  repo file `deploy/vpnbot-hy2-auth.service` and the default of `HYSTERIA2_AUTH_SERVICE_NAME`
  (`config/settings.py`, `.env.example`, the protocol-uninstall helper, the docs). While
  `HYSTERIA2_ENABLED=true`, `scripts/deploy.sh` compares it with
  `${HYSTERIA2_AUTH_SERVICE_NAME}.service` in Phase 1 (diff shown, `systemd-analyze verify`, a
  symlink there stops the deploy), installs it verbatim in Phase 2 next to `vpn-bot.service`
  (an absent file is installed, never enabled or started), the sidecar restart then runs it and
  DEPLOY OK reports the open-files limit of the restarted process; a rollback puts the previous
  file back. `UNIT_SET` and the unaccounted-files scan map the repo file to the `.env` name.
- **Host hygiene, part 2 (docs/host-state.md#host-hygiene).** Masked (never purged) on both
  roles: `snapd.socket`, `snapd.service`, `snapd.seeded.service` (now on the relay too) and
  `multipathd.socket`, `multipathd.service` (the root of both hosts is a plain disk); each socket
  before its service. After a successful deploy (both roles) every local branch merged into
  `origin/main` — not the current one, not `main` — is deleted when it is an ancestor of
  `origin/main` (`git update-ref -d` with the listed sha, never `-D`; a refusal is a WARN — see
  *Fixed*); DEPLOY OK carries `merged branches : …`.
- **Deploy: the new venv's TLS context is probed before the bot starts on it.** After PR #269
  the new bot died on its first start with `FileNotFoundError` on `certifi/cacert.pem`, looped
  and was rolled back — a fault `pip check` cannot see. `scripts/deploy.sh` Phase 2 now runs
  `ssl.create_default_context(cafile=certifi.where())` (what aiogram's `AiohttpSession` does on
  its first request) in the prod venv right after `pip install` + `pip check`. The deps go into
  the live venv after `vpn-bot` is stopped, so a failure leaves through the existing rollback
  (`.venv` ← `.venv.prev`) and the bot is never started on that venv. The `PHASE1_ONLY` report
  shows the probe on the current venv, `DEPLOY OK` its result on the new one.
- **Deploy: a rollback restarts the sidecars the deploy restarted.** A rollback after the
  sidecar step (a log-scan hit, a failing PR hook, hy2-auth failing after the subscription
  endpoint came back) used to leave `vpn-bot-subscription` / hy2-auth running the new code on a
  host rolled back to `PREV_SHA`. The rollback now restarts exactly the units the deploy
  restarted — never an absent or inactive one — after the tree, the venv and the DB are back
  and `vpn-bot` is started, with the same checks (`wait_unit_active`, the subscription
  endpoint's ~20 s bind window, the hy2-auth port). One that does not come back is a loud
  `SIDECAR NOT RESTORED … MANUAL ACTION REQUIRED` line in the `ROLLBACK REPORT`, with no second
  rollback.
- **Deploy: the live checkout is always on local `main`.** Phase 2 ran
  `git reset --hard origin/main` in whatever branch was checked out — production sat on
  `feat/offsite-system-bundle`, which every deploy rewrote to the tip of `main`. Both roles now
  use `git checkout -f -B main origin/main`, and both rollbacks `git checkout -f -B main
  PREV_SHA` (falling back to a detached checkout of `PREV_SHA` should git refuse the branch, so
  the code always comes back). The no-op run (HEAD already at `origin/main`, no `FORCE`) moves
  the checkout onto `main` too — the same commit, no file changes, nothing restarted. Phase 1
  warns when the checkout is not on `main`, and a real deploy stops before any mutation while
  another worktree has `main` checked out.

## [3.1.0](https://github.com/Egor051/vpnbot/releases/tag/v3.1.0) — 2026-11-16

### Added

- **Relay with one command: the installer's relay mode, the relay agent and pairing from «🧙 Мастер
  настройки → 🛰 Relay → ➕ Добавить relay» (docs/relay.md#installing-a-relay-with-one-command).** A relay has
  **no Telegram bot and never talks to the Telegram API**. **Pairing (main)**: the bot generates its relay key
  once (`/etc/vpn-bot/relay_ssh/id_ed25519`, ed25519 via `cryptography`, `0600`, never replaced, refused when
  not private) and issues a code — `base64url(JSON{v, target_host, ports ["443/tcp","443/udp"], main_pubkey,
  one_time_token, exp = 30 min})`, `target_host` the main server's **DNS name**, never an IP
  (`services/relay_pairing.py`) — plus ONE command: the installer of the bot's own commit, its sha256 pinned,
  the code on stdin (`printf` builtin, never an argv). Issuing is TOTP-gated (`relay_pair`). **Installer
  (relay)**: `install.sh --relay` / mode `2` — the code is the only input (no token, no Telegram ID, no Bot
  API reachability check); read-only preconditions (key login for root judged by `sshd -T -C …`, sshd_config
  never written; ufw not enabled; the target resolves; no forwarded TCP port is an sshd port; not a main
  server); then nftables, the checkout, a relay `.env` with `RELAY_UPSTREAM_HOST`, `pairing.json` (the
  token's sha256 only), `vpn-relay-apply` + `vpn-relay-agent`, `vpn-relay.service` and
  `vpn-relay-resolve.{service,timer}`, and one `restrict,command="/usr/local/sbin/vpn-relay-agent"` line in
  root's authorized_keys (an unrestricted copy of the same key goes). A running relay is swapped with
  `systemctl reload` (new `ExecReload=` = the same atomic `nft -f`), never restarted. Verification:
  `vpn-relay-apply check` and **exactly one DNAT rule per forwarded port in the whole ruleset**. **Adoption**:
  a hand-made relay (`/etc/vpn-relay.nft`, `vpn-relay.service`, `table ip vpnrelay`) is replaced atomically
  (same table name, one transaction), everything old kept in `/var/backups/vpn-relay/adopt-<ts>/`; new
  manifest records `adopted`, `nft` (the live table restored from its dump in one transaction), `sysctl`,
  `gitref` make the rollback put it all back. **Agent** (`scripts/vpn-relay-agent`, stdlib Python, the forced
  command): a full-string whitelist of `SSH_ORIGINAL_COMMAND` — `hello <token>` (sha256, constant time, within
  the expiry; nothing else before it), `status`, `apply target=<dns> tcp=<ports> udp=<ports>` (strict; an sshd
  port refused; `.env` put back on a failed apply/check), `update` (newest `vX.Y.Z`, never backwards, in a
  transient unit, rolled back), `uninstall` (in a transient unit; only on an installer relay); everything else
  exit 2 before anything runs. **Completion**: the operator sends the relay's address; the bot connects (trust
  on first use: the host key pinned, then `StrictHostKeyChecking=yes` under `HostKeyAlias`), runs `hello`,
  checks TCP and UDP through the relay, registers it in `relays` (its source IPs — the anomaly detector's
  exclusions — are the address it is reached at and its reported egress) and the health loop alerts on it.
  **Management** from the wizard: list, status, «Обновить», «Порты / цель», «Удалить» (uninstall + the row;
  TOTP: `relay_update`, `relay_apply`, `relay_uninstall`). Schema **v43**: `relay_agents`, `relay_pairings`
  (the token cleared when a pairing ends).
- **`RELAY_UPSTREAM_HOST` and `vpn-relay-apply resolve` (docs/relay.md#a-dns-name-as-the-upstream).** nftables
  resolves names only at load, so the helper resolves the name itself at every render (the live address kept
  among several A records, the last-known address as the boot fallback for the same name; exit `20` otherwise)
  and `vpn-relay-resolve.timer` re-resolves every 5 minutes, reloading the table atomically only when the
  address changed.
- **Relay health: UDP.** With Hysteria2 on, the relay health loop (and the pairing check) also sends a QUIC
  packet with a greasing version through the relay — answered by version negotiation (RFC 9000 §6) — after a
  control probe to 127.0.0.1, so UDP is never called down when this host's own server does not answer either.
- **CI: `relay-installer-e2e`** on a real ubuntu-24.04 VM: a hand-made relay, an injected failure that must
  restore it exactly, the adopting install with one DNAT per port, the agent over a real ssh (whitelist,
  injections, interactive login and forwarding refused), apply, the resolve timer, uninstall.

- **Setup wizard: «🧙 Мастер настройки» in the admin panel (docs/wizard.md), SUPERADMIN only.**
  Every mode is a fixed set of root helpers in `scripts/wizard/` (stdlib Python), installed to
  `/usr/local/sbin` by deploy.sh (`OUT_OF_REPO_HELPERS`, `required` on main) and on a fresh host
  by `scripts/install.sh` (`INSTALL_HELPERS`, manifest-backed, rolled back on failure):
  `vpn-bot-wizard` (the only entry point: `launch --mode M --run N --phase plan|execute
  [--param k=v]`), `vpn-bot-wizard-lib`, `vpn-bot-wizard-selfcheck`, `vpn-bot-wizard-dump`,
  `vpn-bot-wizard-update`. No command execution, no «shell»: the launcher refuses any mode,
  run id or parameter outside its typed table (exit 2, before anything runs); the bot types
  the same parameters first (`services/wizard_modes.py`, a test keeps the tables equal). Helper
  model: one sudoers grant, `/usr/local/sbin/vpn-bot-wizard launch *`; `launch` re-enters PID 1's
  mount namespace (the non-root unit's `ProtectSystem=strict` is inherited through sudo). A phase starts ONLY
  through `systemd-run --unit=vpn-bot-wizard-<id> --collect`, so a run survives the bot's
  restart; the unit holds `/run/vpn-bot-wizard.lock` and drives the contract `plan` (dry run)
  → `apply` → `verify` → `rollback` on failure. Progress is JSON lines in
  `/var/lib/vpn-bot-wizard/<id>.status`; the bot edits one message with it, shows the plan with
  «✅ Применить» / «✖️ Отменить» (30 minutes), and the final report. **Resume**: after a restart
  the bot finds the active run, follows the status file and the unit and sends the report
  exactly once (`reported_at`); the monitor never logs a traceback (it runs inside deploy.sh's
  post-restart log scan). New table `wizard_runs` (schema v42): `active = 1` + a UNIQUE index
  is the global lock — one active run. «📜 История» with the state, the log as a file (redacted
  again on the way out) and the dump. Every action is audited (entity `wizard`).
- **Wizard mode «Самопроверка»** (read-only): listeners (`vpn-bot-ufw-apply listeners`), the
  WARP fwmark table and its `ip rule`/default route (when WARP is deployed), `systemctl
  --failed`, certificate expiry (acme.sh certificates, `/etc/hysteria/cert.pem`,
  `SUBSCRIPTION_TLS_CERT`) and acme.sh `Le_ReloadCmd`, out-of-repo helper drift, owner/mode of
  the DB and `.env`, free disk, `reboot-required` — green / yellow / red. Optional **daily run**
  that alerts the superadmins ONLY on a deviation.
- **Wizard mode «Диагностический дамп»** (read-only): versions, `HEAD`, live vs checkout schema,
  units, listeners, `ip rule`, the tail of `bot.log` and Xray's `error.log` judged by the
  timestamp of the LAST ERROR line, not by the count — redacted with the patterns of
  `utils/redact.py` (a test keeps the helper's copy identical); `verify` refuses a file that
  still matches a secret pattern. Sent as a file.
- **Wizard mode «Обновить бота»**: the plan is `git fetch` + the commits `HEAD..origin/main` +
  the schema migration + `CHECK=1 redeploy.sh` (Phase 1), and records the exact `origin/main`
  revision it shows (a no-op only when `HEAD` IS that revision; local commits not on
  `origin/main` are named as lost by the deploy); after the confirmation the full redeploy runs in the wizard's unit — only
  for that revision (origin/main moved since the plan: nothing is deployed); the report after the restart is DEPLOY OK (`succeeded`),
  the ROLLBACK REPORT (`rolled_back`), or `failed` without a report.
- **`REDEPLOY_ATTACH=pipe`** for `scripts/redeploy.sh`: `systemd-run --wait --pipe` under `set -o
  pipefail` for a caller without a terminal (the wizard) — the wrapper waits and exits with
  deploy.sh's code. Default `pty` is unchanged; any other value is refused before any work.
- **The helpers' library** (`vpn-bot-wizard-lib`): a dead-man (`systemd-run --on-active=<N>`
  timer running `<helper> rollback --deadman` unless disarmed) for future steps that touch the
  network, a backup (tar.gz + sha256 manifest) before a change with restore, the redacted run
  log `/var/log/vpn-bot-wizard/<id>.log`.
- **TOTP second factor for superadmins: «🔐 Безопасность» (docs/wizard.md#totp).** RFC 6238 on
  stdlib `hmac`/`hashlib`/`struct` (`utils/totp.py`, RFC 4226 + RFC 6238 vectors in the tests),
  no new dependency (the QR uses the existing `qrcode`; the otpauth URI and the base32 secret
  are always shown as text too). Enrollment: QR + secret → the current code → 10 one-time
  backup codes shown once → on; the messages with the secret, the QR, the codes and every typed
  code are deleted. The secret is Fernet-encrypted with `/etc/vpn-bot/totp.key` (0600, created
  on the first enrollment, never replaced while credentials exist); backup codes are stored as
  `hashlib.scrypt` only and redeemed once; reissuing needs a TOTP code. Checks: ±1 step, replay
  guard (`last_used_step`), 5 wrong codes in a row → 15-minute lock + an alert to every
  superadmin, kept in the database. Asked before dangerous actions — removing a protocol from
  the server, disabling a protocol (deletes its keys), deleting a relay with its keys, the
  wizard's dump and update — with a 5-minute elevation that a restart drops; disabling needs a
  TOTP or backup code. Offered as an optional step right after the first-superadmin claim.
  Emergency reset without phone and codes: `sudo vpn-bot-totp-reset <telegram_id>` (root CLI,
  `OUT_OF_REPO_HELPERS`, audit `totp_reset_cli`). New tables `totp_credentials`,
  `totp_backup_codes` (schema v42).

- **One-command installer: `scripts/install.sh` (docs/install.md).** On a fresh Ubuntu 24.04 host
  (`x86_64`/`aarch64`, systemd) it asks the mode — `1) main server`, `2) relay` (not in this
  version: exits `2` with nothing changed on disk) — and the bot token (hidden input, format
  `^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$`, checked with `getMe` through `curl -K -`, so the token never
  reaches an argv, the log or the terminal; the username comes from `getMe`). Then: apt packages,
  a checkout of the latest release tag (`INSTALL_REF` overrides) in `/opt/vpn-service`, a venv
  from `constraints-hashed.txt` with `--require-hashes`, `.env` from `.env.example` (token,
  `ADMIN_IDS` empty, every `*_ENABLED=false`, `root:root 0600`), `vpn-bot-db-perms` and
  `deploy/vpn-bot.service` verbatim — the root/api model is unchanged. Readiness is the
  `Run polling` line in `bot.log` after the pre-start byte offset (90 s, no fixed sleeps; a
  failed unit or an extra restart ends the wait), then that range is scanned for
  ERROR/CRITICAL/Traceback. **Atomic**: a manifest of every path, unit and replaced file, written
  before each is created, rolled back in reverse on any error or signal; apt packages are only
  logged. `flock` on `/run/vpn-bot-install.lock`; refuses while `vpn-bot-deploy.service` runs.
  **Idempotent**: a re-run on an existing install is a REPAIR that never writes `.env` or the
  database (the superadmin check opens it `mode=ro`), reinstalls the helper and the unit,
  restarts and checks; `--reclaim` only issues a new claim. Log
  `/var/log/vpn-bot-install.<ts>.log` (token and claim code redacted) plus the manifest. Test
  seams `INSTALL_SELFTEST=1` (like `DEPLOY_SELFTEST`), `INSTALL_INJECT_FAILURE=<step>` and
  `TELEGRAM_API_BASE`.
- **The first superadmin claims the bot with a one-time deep link.** The installer draws a 128-bit
  code, stores only its sha256 and a 30-minute expiry in `/etc/vpn-bot/claim.json` (root `0600`),
  and prints `https://t.me/<bot>?start=claim_<code>` plus a QR (`qrencode -t ANSIUTF8`, fed on
  stdin). `/start claim_<code>` (private chat only) works only while there is no superadmin in
  `ADMIN_IDS`, in the new `claimed_superadmins` table, or as a SUPERADMIN role; the hash is
  compared with `hmac.compare_digest`, the expiry checked, attempts rate limited (5/hour per
  user, 20/hour overall). Success, atomically: claim.json renamed away, then one transaction for
  the claim row, the role and the `superadmin_claimed` audit row (on failure the file is put
  back), then the admin command menu. Every failure gets one generic answer; the code is never
  logged. **With `ADMIN_IDS` set the claim is completely inert** — claim.json is not even opened.
- **Effective superadmins = `ADMIN_IDS` ∪ claimed** (`services/superadmins.py`): a live set that
  replaces `Settings.admin_ids` at startup, so roles, alerts, the command menu and maintenance
  see a claim at once, without a restart.
- **`TELEGRAM_API_BASE`**: the Bot API server the bot talks to (aiogram `TelegramAPIServer`);
  `https`, or `http` only towards a loopback host. Empty keeps `api.telegram.org`.
- **CI: `installer-e2e`** runs the whole installer as root on a real ubuntu-24.04 VM against a mock
  Bot API (`tests/e2e/`): relay changes nothing; a failure injected after the bot started leaves
  no manifest path; a real install is active with `NRestarts=0`; the claim makes the operator
  superadmin, alerts reach them without a restart, a second claim is refused; a re-run is a
  repair with `.env` and `vpn.db` byte-for-byte unchanged.
- **Release: `install.sh` and `SHA256SUMS` are attached to every `v*` release**
  (`.github/workflows/release-installer.yml`). README: download both, `sha256sum -c
  --ignore-missing`, `sudo bash install.sh` — never `curl | bash` from a branch.

- **The main server's UFW is computed from the repo and `.env`, and owned by one helper
  (docs/host-state.md#the-firewall-ufw).** New root helper `scripts/vpn-bot-ufw-apply` (stdlib
  Python, `OUT_OF_REPO_HELPERS`, `required` on main): `plan` (read-only, `key=value` lines),
  `apply`, `listeners`, `status`, `save`/`restore`, `deadman-check`, `confirm`. **The set**: one
  module table — `xray` → `XRAY_PUBLIC_PORT/tcp`, `hysteria2` → `HYSTERIA2_PORT/udp`, `socks5` →
  `SOCKS5_PORT/tcp`, `subscription` → `SUBSCRIPTION_PUBLIC_PORT/tcp`, `mtproto` → `MTPROTO_PORT/tcp`,
  `awg` → its `ListenPort/udp` + `route allow in on <AWG_INTERFACE> out on <WAN> from <AWG_NETWORK>`;
  a module is in it only while `.env` enables it and it has no uninstall marker — plus the ssh
  ports (`SSH_PORT`, both ports during a migration: the SSH port plan's `listen` set) and
  `deploy/host/ufw/extra.list` (`role|rule|reason`, reason ≥ 20 characters; also
  `closed <port>/<proto>` for a listener closed on purpose; empty — every measured rule is a
  module's or ssh's). Policies from `deploy/host/ufw/policy`, seeded from the measurement
  (`incoming deny`, `outgoing allow`); **routed is never touched**. Each rule carries
  `vpn-bot:<module|ssh|extra>`. `apply` adds what is missing (a missing v4 or v6 copy too —
  IPv6 counted as ufw counts it: `IPV6=yes` and a kernel with IPv6), relabels a matching rule
  without our comment in place (ufw updates the comment, the port never closes), deletes a marked
  rule that is not in the set and an **unmarked rule that matches the table** (a module switched
  off or removed, an old ssh port — so the route rule of the removed AWG and the old `22/tcp` of
  the measured main leave; a route rule with `ufw route delete`, which ufw 0.36 requires —
  measured), and only WARNs about any other unmarked rule. Rules are read from `ufw show added`
  and `/etc/ufw/user*.rules` (`### tuple ###`, one file per family), whose text format was
  checked against ufw 0.36.2's own `get_command`. **Never a lockout**: a rule for the port sshd
  really listens on (`sshd -T`, ssh.socket's `Listen=`, `ss`) is never deleted, and nothing is
  deleted when that port cannot be told; enabling an inactive ufw and a new incoming policy run
  under a **dead-man** as the relay's input filter does (#328): a transient timer checks every
  minute and keeps the change only with a proof from the SSH port migration — a new connection
  from outside in the sshd log (new read-only `vpn-bot-ssh-port proof-journal`) or «Подтвердить»
  in the bot — else reverts it after 10 minutes; after a reboot `vpn-bot-ufw-deadman.service`
  (pulled in by `vpn-bot-host-check.service`) re-arms or reverts. An ordinary deploy changes no
  policy and arms no dead-man. **Listeners**: every public or wildcard TCP `LISTEN` must be
  allowed or declared closed; UDP only on the module table's ports; the listen-port of an awg/wg
  interface (`awg show all listen-port`, never hardcoded) and outgoing sockets on a private
  address (`172.16.0.2:*`) are INFO. **Deploy**: Phase 1 has a section «UFW» (and a report
  block) and stops on a refused plan, a main server without ufw, or a listener nobody allowed;
  Phase 2 saves the UFW state right after the helpers (before the SSH port opens anything),
  applies after the host files and the SSH port state, checks the listeners — a failure is
  `rollback_now`, which restores the saved state — and DEPLOY OK prints `ufw: …`. **The bot**:
  switching a protocol on in «Модули протоколов» and removing one from the host run
  `vpn-bot-ufw-apply apply` (new exact sudo grant: `apply`, `confirm *`); a policy change waiting
  for its proof is announced once with «Подтвердить». **Host check**: family `ufw` — a missing
  rule (or copy), a marked rule outside the set, a wrong policy and an inactive ufw are
  `MISMATCH`, an unmarked rule outside the set `LATENT`; `--pre-install` makes what the deploy
  fixes `PENDING`.

- **The SSH port is one setting, `SSH_PORT`, and moves by itself on both roles
  (docs/host-state.md#the-ssh-port).** `SSH_PORT` in `.env` of the main server and of a relay
  (absent = 54321: the main server does not change, an existing relay moves from the package's 22
  at its next deploy). Refused before anything changes when it is not a port, the TCP port of a
  service of the role (main: 443, `XRAY_XHTTP_PORT`, `SUBSCRIPTION_*_PORT`, `SOCKS5_PORT`,
  `MTPROTO_*PORT`, `HEALTH_PORT`; relay: the forwarded, extra and closed TCP ports) or a port
  another process listens on. `deploy/host/ssh/ssh.socket-override.conf` is a template now (opts
  `render=ssh-port`; for 54321 it renders byte-identical to the old fixed file) and goes to both
  roles; new `/etc/ssh/sshd_config.d/00-vpn-bot-port.conf` carries `Port <SSH_PORT>` — ssh.service
  started without the socket listens there too — and `LogLevel VERBOSE`. A change is a migration
  in two automatic phases. **Phase 1** (a deploy): ssh.socket listens on the old port AND
  `SSH_PORT`; the firewall follows (relay: `vpnrelay_input` takes the ports from `ss`; main: UFW
  opens `SSH_PORT` first with a rule `vpn-bot:ssh-migration`, or `vpn-bot-ufw-apply apply` where
  that helper exists); the old port is not touched; the state goes to
  `/var/lib/vpn-bot/ssh-migration.json`. **Phase 2** only after a proof that `SSH_PORT` works from
  outside — main's probe of the relay (`input.confirmed`, `confirmed_by=main-probe`), a connection
  from a non-local address on `SSH_PORT` in the sshd log (`Connection from … on … port N`, which
  openssh 9.6 of noble writes only at `LogLevel VERBOSE` — measured with the package's sshd), or
  «Подтвердить» under the bot's message to the superadmins (`vpn-bot-ssh-port confirm` through a
  new exact sudo grant): the old port leaves the socket, the Port drop-in and the firewall (UFW: the
  rules for exactly that port deleted, the migration rule relabelled `vpn-bot:ssh` in place).
  Without a proof there is no phase 2; every deploy, the boot run and the daily run of
  `vpn-bot-host-check.timer` (its service now `Wants=` the new oneshot `vpn-bot-ssh-port.service`)
  look for one, and so do DEPLOY OK and the button. **No `ALLOW_SSH_CHANGE`** for these steps (a
  host copy that is the rendering of the live ports); a hand edit still needs it. Each phase is
  post-checked (`sshd -t`, the socket active, `systemctl show -p Listen` exactly the planned ports,
  each answering SSH, a removed port no longer listening): a failure is `rollback_now` in a deploy —
  files, state file and the UFW rule back — and a revert to the previous set in `advance`. Open
  sessions survive: `ssh.service` is `KillMode=process`, each session its own sshd child. New
  helper `scripts/vpn-bot-ssh-port` (stdlib Python, `OUT_OF_REPO_HELPERS` of both roles): `plan`,
  `render`, `record`, `firewall-open|undo|close`, `advance`, `confirm`. The deploy prints
  `ssh port: migrating A -> B (waiting for proof: …)` in Phase 1, the report and DEPLOY OK. The
  host check has a family `ssh-port`: `MISMATCH` when `SSH_PORT` is not where ssh listens and no
  migration started, `PENDING` in phase 1, and afterwards the fallback (`sshd -T`) must listen on
  `SSH_PORT`. The pristine proof of `sshd_config` runs with the rendered Port drop-in and names a
  `Port` line of the host's `sshd_config` (it accumulates). The bot tells the superadmins once when
  phase 1 starts (with the button) and once when it is done.

- **Relay: main confirms the input filter itself — `POST /relay/ssh-probe`
  (docs/relay.md#main-confirms-the-filter-post-relayssh-probe).** The first deploy of a new relay,
  and every change of the filter's TCP set, used to wait for `vpn-relay-apply input-confirm` from a
  new ssh session. What that proves — a NEW TCP connection from outside reaches the SSH port
  through the filter — main now proves. **Main**: the subscription endpoint has a second route,
  `POST /relay/ssh-probe`. Rate limit first (6 per 60 s per peer, its own bucket, always on, so a
  `429` cannot tell a relay from anyone); then the peer must be inside the source IPs of an
  ENABLED relay of the `relays` table, read live (else, and while `SUBSCRIPTION_ENABLED=false`, the
  server's usual empty `404`; loopback/link-local/multicast/reserved and non-mapped IPv6 peers are
  nobody); then the body must be a JSON array of 1–4 distinct ports in 1..65535 (else an empty
  `400`). Main TCP-connects back to the caller's own address — never one from the request — on
  each port, concurrently, 5 s each, and answers `{"<port>":"ok"|"fail"}`. Log: the relay's name
  and the verdicts, no address, no token. **Relay**: after an `apply` that left the filter PENDING
  (dead-man armed, tables and sysctls in place), `vpn-relay-apply` POSTs the SSH ports with `curl`
  to `RELAY_CONFIRM_URL` (new; default `https://<RELAY_CHECK_SNI>:2096/relay/ssh-probe`, `off` = no
  probe) — TLS verified, no proxy, no redirect, `--resolve` pinned to `RELAY_UPSTREAM_IPV4`, one
  retry on a network error. Every SSH port `ok` → the very path `input-confirm` runs (now one
  function, `confirm_pending`): dead-man stopped, marker written with `confirmed_by=main-probe`
  (`input-confirm` writes `confirmed_by=ssh-session`). Anything else — no URL, no curl, main
  unreachable, `404`, a failed port, more than 4 SSH ports, an SSH port that is also forwarded —
  leaves it PENDING with the reason in `${RELAY_RUN_DIR}/input.probe`; the dead-man reverts it
  unless `input-confirm` comes, which works as before. The probe never fails `apply`.
  `input-status`: `CONFIRMED by main probe (tcp …; …)` right after such an apply,
  `PENDING CONFIRM (reverts at …) — <why main did not confirm it>`, `OK (…; confirmed … by
  <who>)`. **Deploy**: DEPLOY OK prints `input filter : CONFIRMED by main probe …` with no «!!»
  block, or the PENDING line with the reason in the «!!» block; Phase 2 backs up
  `/etc/vpn-relay/input.confirmed` and the rollback restores it (a confirmation main wrote during
  the restart is for a set that is no longer live) and drops the probe note. A new relay is added
  in the admin panel (enabled) BEFORE its first deploy.

- **Relay: INPUT filter — `table inet vpnrelay_input`, policy drop, owned by
  `vpn-relay-apply` (docs/relay.md#the-input-filter).** Nothing filtered what came in to the
  relay itself (ufw masked, nftables.service disabled, only `table ip vpnrelay`). The helper now
  renders a second table in the same atomic `nft -f`: one `hook input` chain, policy drop —
  lo, established/related, invalid drop, ICMP, ICMPv6 (NDP), the DHCPv6 client
  (`ip6 saddr fe80::/10 udp dport 546`), the SSH ports, `RELAY_INPUT_EXTRA_TCP` /
  `RELAY_INPUT_EXTRA_UDP` (new, empty by default). The forwarding table stays byte-identical to
  the captured one in every scenario. **SSH ports are discovered, never hardcoded**:
  `ss -Hltunp` listeners of `sshd`/`sshd-session` on non-loopback addresses, or held by systemd
  for a port `ssh.socket` declares; none found → `no SSH port found — refusing to install a drop
  policy`, exit 8, nothing applied. **Access without a console**: the first enable and any change
  of the TCP set (hash vs `/etc/vpn-relay/input.confirmed`) arm
  `systemd-run --on-active=300 --unit=vpn-relay-input-deadman … input-off` BEFORE the table goes
  in (cannot arm → exit 9, nothing applied); `vpn-relay-apply input-confirm`, accepted only from an
  ssh session that began after the filter was applied, stops it and writes the marker;
  `input-off` removes only `vpnrelay_input` and logs why. The confirmed set needs no dead-man, so
  an ordinary deploy stays automatic; DEPLOY OK prints `input filter: PENDING CONFIRM (reverts at
  …)` instead of OK while one is pending. `check` verifies the table (16 absent / present with
  `RELAY_INPUT_FILTER=off`, 17 differs) and fails with 18 on a port that listens on a public
  address but is filtered (`RELAY_INPUT_CLOSED_TCP/UDP` declare one that must stay closed). New
  knob `RELAY_INPUT_FILTER=on|off` (default on); new commands `input-confirm`, `input-off`,
  `input-status`. The deploy backs up the input table and rolls it back with its dead-man state
  (a filter still waiting for confirmation is removed, never restored). `vpn-relay.service`:
  `After=ssh.socket ssh.service`, `ExecStop` removes both tables. Host check: `ufw.service`
  `UnitFileState=masked` is a relay invariant — UFW's forward chain (policy DROP) would drop the
  relayed 443.

- **Host files: class `pristine` — the deploy puts a package's own file back to its PACKAGE
  DEFAULT by itself (docs/host-state.md#package-defaults-class-pristine).** No manual script on a
  new host and every later hand edit undone the same way. Entry:
  `<dpkg:<package>|ucf:<template>>|<dst>|<mode>|<owner>|pristine|<role>`; seeded:
  `/etc/systemd/journald.conf` (`dpkg:systemd`) and `/etc/systemd/resolved.conf`
  (`dpkg:systemd-resolved`) on main, `/etc/ssh/sshd_config` (`ucf:/usr/share/openssh/sshd_config`)
  on both roles. The copy: for dpkg the `.deb` of the installed version from
  `/var/cache/apt/archives`, else `apt-get download <pkg>=<ver>` into the deploy's work directory,
  `dpkg-deb --fsys-tarfile | tar -xO`, md5 = `dpkg-query ${Conffiles}`; for ucf the template, md5 =
  the owning package's md5sums, `<dst>` registered in `/var/lib/ucf/hashfile` (what ucf registered —
  on both hosts the template plus `PermitRootLogin yes` from the provider's debconf answer — is
  reported, not restored). No verified copy → `WARN cannot restore: <why>`, file untouched, the
  deploy goes on. Phase 1 proves the effect unchanged before any mutation:
  `vpn-bot-host-check --pre-install --pristine <dst>=<copy>` compares every key of the family (and
  sshd's Match blocks) with and without the copy — a key only the hand edit carries is a FAIL
  (`<file> sets <key>=<value> that no repo file carries — move it into a repo drop-in first`) — and
  for `sshd_config` `sshd -T` on private trees must be byte-for-byte equal; that proof replaces
  `ALLOW_SSH_CHANGE` for `sshd_config` (a documented exception). Phase 2 installs atomically (tmp +
  `mv`), then restarts journald / reloads resolved with the `getent` probe / reloads ssh with the
  listen check; a failure rolls back and repeats the post-action. A modified conffile with an entry
  is PENDING in `--pre-install`, not WARN. The one exception to "the deploy never writes a
  conffile": only a pristine entry, only with a copy the package manager's md5 vouches for.

- **Host invariants: the EFFECTIVE host state, checked at deploy, at boot and daily
  (docs/host-state.md#effective-state).** `MANAGED_HOST_FILES` guarantees a repo file lies on the
  host byte for byte; it never said whether the file is in effect. On the relay
  `00-vpnrelay-keyonly.conf` (`PasswordAuthentication no`) beat `50-cloud-init.conf` (`yes`) and
  active `yes` lines in the main `sshd_config` only by parse order, and the deploy stayed green.
  New `scripts/vpn-bot-host-check` (bash, strictly read-only: it writes only its state file) is the
  one implementation, run by deploy Phase 1 (`--pre-install`: the host as Phase 2 will leave it),
  Phase 2 and the new `vpn-bot-host-check.timer` (5 min after boot, then daily; both roles). Rows:
  **BEATEN** (another file outranks a repo value), **MISMATCH** (`sshd -T` / `sysctl -n` /
  `systemctl show` ≠ the files; a shadowed, masked or reload-pending repo unit; a repo timer not
  enabled+active; an invariant that does not hold), **LATENT** (right now, but a loser that is
  neither repo nor vendor holds another value — the row prints the winner, the losers and
  `winner gone -> <value> from <file>`), WARN (cloud-init alive, `logrotate -d` lines starting with
  `error:` and duplicate entries, `NOPASSWD: ALL`, login accounts with a password or keys, keys
  living only in a modified conffile — never a key or a hash in the output). Vendor = `/usr/lib`,
  `/lib`, `/usr/local/lib`, or an `/etc` file a package owns (one batched `dpkg -S`) whose md5 is
  its `${Conffiles}` line. Precedence per family: sshd (Include in place, C-order globs, relative to
  `/etc/ssh`, first wins, main file included, Match excluded and listed, aliases), sysctl (boot order
  from `systemd-analyze cat-config sysctl.d`, last wins; the `sysctl --system` order measured with
  `--dry-run`, a differing winner is LATENT), systemd `*.conf` (`cat-config systemd/<x>.conf`,
  `Section.Key`, last wins), units (FragmentPath, NeedDaemonReload, DropInPaths). The sysctl, sshd
  and systemd-conf keys come from the role's repo files automatically; anything else from the new
  `deploy/host/invariants.list` (closed probe set, seeded for both roles). The new
  `deploy/host/accepted-overrides.list` is the only way to accept a LATENT (empty). Result:
  `/var/lib/vpn-bot-host-check/last.json`, atomic, `0644 root`.
- **Superadmin alerts from the host check** (`services/host_check.py`, `HOST_CHECK_INTERVAL`,
  default 300 s, `0` = off): the bot reads `last.json` and alerts through the relay alerts'
  broadcast when a row turns BEATEN/MISMATCH, when a LATENT is new, and once when it is clean
  again — never twice for the same row, across restarts too (`schema_meta`). A relay runs no bot
  and the bot has no channel to it: its verdict stays in its journal and in its Phase 1.
- **Host files: classes `plain` and `resolved`, cloud-init and the main server's DNS in the repo.**
  `plain` installs a file verbatim and reloads nothing; `resolved` validates `[Resolve]`, then
  `try-reload-or-restart systemd-resolved` and `getent ahosts github.com` within 10 s, or rolls
  back (the rollback reloads too). New entries: `/etc/cloud/cloud-init.disabled` (both roles),
  retired `50-cloud-init.conf` and `90-cloud-init-users` (both roles — removed by hand, kept from
  coming back; a retired `sshd_config.d` file now gets `sshd -t` + reload + the port check), and
  on main `/etc/resolv.conf` (plain, byte-identical to the host's, sha256 pinned) and
  `/etc/systemd/resolved.conf.d/10-vpn-bot.conf` (`DNS=1.1.1.1 8.8.8.8`,
  `FallbackDNS=1.0.0.1 8.8.4.4`, taken over from the hand-edited conffile, which the deploy only
  reports). Nothing effective changes on the first deploy.

- **Removing a protocol from the server (docs/protocol-uninstall.md).** Protocol modules offers
  «Disable only» (as before) and «Disable and remove from the server»; a module switched off
  earlier gets «🗑 Remove from the server». A new root helper,
  `deploy/helpers/vpn-bot-protocol-uninstall` (`plan <proto>` → JSON, `apply <proto> <sha256>`),
  removes strictly what its compiled-in manifest names — units, unit files and drop-ins, files and
  directories (each re-checked with `realpath`), UFW rules, `apt-get purge` of `ii` packages,
  `userdel` of users that own nothing left on `/`, one `.env` line, then a marker
  `/etc/vpn-bot/uninstalled/<proto>` — after a verified backup in
  `/var/backups/vpn-bot/uninstall/`, and rolls every step back on an error. The bot re-plans and
  compares the sha256 before the per-client purge, and runs nothing on the host when the purge
  left a record behind. Both privilege models (checkout copy as root; exact-path sudoers grant in
  helper mode). The marker is the source of truth: startup reconcile, the stats collectors, the
  Hysteria2 probe, BackendHealth (UNINSTALLED, never degraded), the anomaly detector, the
  subscription composition and «Enable» all honour it; `deploy.sh` leaves the protocol out of
  `UNIT_SET`, the drift scan, its `MANAGED_HOST_FILES` gate, `OUT_OF_REPO_HELPERS` and
  `WARP_ONESHOTS`. Schema 39 → 40: `protocol_modules.uninstalled_at/_by`, `uninstall_backup`.
- **`deploy/hysteria/install-config.sh` checks the hysteria version before installing.** The
  repo config now needs hysteria >= v2.8.0 (`congestion.bbrProfile`), so the script runs
  `"$HYSTERIA_BIN" version` (default `/usr/local/bin/hysteria`), finds the `Version: vX.Y.Z` line
  below the ASCII banner, and fails closed — before the backup, the temp file or the target are
  touched — when the binary is missing, older than v2.8.0, or prints no parseable version.
  `--selftest` covers it with mock binaries; secret injection, backup, `0600 hysteria:hysteria`
  and the no-restart rule are unchanged.
- **Dashboard traffic by period.** The «📊 Трафик» block now shows, under the lifetime total,
  the last 1/7/30/90/180/365 days (rolling `N×24` hours, the current hour included), deleted
  keys counted. Backed by a new table, `traffic_hourly` (schema **v39**): one row per
  `(hour_utc, key_id, protocol)`, `hour_utc = unix_time // 3600`, filled by the xray/AWG/hysteria2
  pollers with exactly the delta they add to `vpn_key_traffic_stats`, in the same transaction.
  No foreign key to `vpn_keys`, so deleting a key keeps its buckets. Nothing is backfilled —
  the lifetime totals carry no time — so the windows start empty after the upgrade («нет данных
  за период»), and until 365 days have been recorded the block says where the history starts
  («(данные с DD.MM.YYYY HH:MM UTC)»). Buckets older than 400 days are pruned by the same
  pollers, at most once an hour. The block is now localized (ru/en).
- **System bundle: an exclusion policy you can see and tune (docs/operations.md#what-the-system-bundle-leaves-out).**
  The walk now leaves out config copies — `*.bak`, `*.bak.*`, `*.bak-*`, `*.bak[0-9]*` (the
  bot's own `config.json.<stamp>.<token>.bak`, `install-config.sh`'s `config.yaml.bak.<stamp>`,
  hand-made `cert.pem.selfsigned.bak` / `config.yaml.bak443` / `config.json.bak-<date>`; the
  live config is already bundled, and in `/etc/amnezia` each copy was one more copy of the AWG
  private keys) — and acme.sh's own ~276 hook scripts under `/root/.acme.sh/{dnsapi,deploy,notify}`,
  which a reinstall of acme.sh brings back. The set is `DEFAULT_OFFSITE_SYSTEM_EXCLUDE` in
  `config/settings.py`: `OFFSITE_BACKUP_SYSTEM_EXCLUDE` replaces it (empty = the default),
  `OFFSITE_BACKUP_SYSTEM_EXCLUDE_EXTRA` adds to it. Globs are `fnmatch`ed against the full path
  (`*` crosses `/`), symlinks by the link's own path; a glob that is neither absolute nor starts
  with `*` stops the bot at startup. Matches stay in `MANIFEST.json` as `excluded_by_policy`,
  without content. The SSH host private key exclusion stays a separate hard policy that no
  setting can switch off. The manifest `summary` gains `skipped_by_reason` — every left-out
  entry counted by reason, so what the policy cut and what was lost to errors or size limits
  are each one number; `symlinks` now counts only the links recorded.

- **Host state as code (docs/host-state.md).** `scripts/deploy.sh` now owns the host files that
  lived only on the servers: a new registry, `MANAGED_HOST_FILES`
  (`"<src>|<dst>|<mode>|<owner:group>|<class>|<role>[|gate=…;legacy=…]"`), with the sources under
  `deploy/host/`. Each class has a validator that Phase 1 runs on the candidate before anything
  changes (`logrotate -d`, keys under `/proc/sys`, `systemd-analyze verify`, `[Section]`
  structure, `<hook> --dry-run`, `sshd -t` on the composed config) and a post-action that Phase 2
  runs only when the file actually changed (`sysctl -e -p`, `daemon-reload` + `enable --now` for a
  timer that was enabled or new, `restart systemd-journald`; logrotate, networkd and the hook
  need none). Main: `/etc/logrotate.d/xray`, `even-day-reboot.{service,timer}`, five
  `/etc/sysctl.d` files, a journald drop-in (`SystemMaxUse=500M`, replacing the hand edit of the
  dpkg conffile `journald.conf`, which is only reported), the networkd foreign-rules drop-in (no
  longer "install by hand"), the acme hook at `/usr/local/sbin/acme-reload.sh`, the two ssh files,
  and the danted / MTProxy drop-ins (the latter gated on `MTPROTO_ENABLED`, with its old name
  `vpnbot-managed.conf` renamed when identical). Relay: its key-only sshd drop-in. **Retired**
  files (`class absent`: `99-amneziawg.conf`, `warp-sample.{service,timer}`,
  `site-freshen.sh`) are disabled and removed — unless cron, a unit or `.env` still names them,
  which fails Phase 1. Every path is staged into the backup archive first, and both rollbacks
  restore it (or remove it again) and re-apply unit enablement, sysctl values, journald and ssh.
  The relay's helper/unit/sysctl restore goes through the same `stage_host_paths` /
  `restore_host_paths` pair, line for line as before.
- **Phase 1 reports host files nothing accounts for** — in `/etc/systemd/system` (and its
  drop-ins), `/etc/sysctl.d`, `/usr/local/{s,}bin`, `/etc/logrotate.d`, `/etc/cron.d`, the
  crontabs, `/etc/ssh/sshd_config.d`, `/etc/nginx/conf.d` and `/etc/systemd/*.conf.d`: anything
  not deployed for the host's role, not owned by a package (one batched `dpkg -S`) and not in
  `deploy/host/known-unmanaged.list` (`<glob>  # <installer|provider|backup-only|deployment-local>
  — <reason>`) is a WARN with its mtime, and a drop-in for a unit that does not exist is called an
  orphan. Never fatal.
- **`ALLOW_SSH_CHANGE=1`** (forwarded by `scripts/redeploy.sh`). An ssh file on the host that
  differs from the repo is never replaced on its own: Phase 1 shows the diff and stops before any
  mutation. With the knob — and a second ssh session open — Phase 2 installs it, reloads ssh or,
  for a `ListenStream` change, restarts `ssh.socket` and a running `ssh.service` (which would
  otherwise keep its old sockets), and rolls back unless ssh is active, listening and answering
  with an SSH banner; a restored config that fails `sshd -t` is left unreloaded and reported.

- **Relay: conntrack limits from the relay's `.env` (docs/relay.md#conntrack).** Two new keys —
  `RELAY_CONNTRACK_MAX` (`net.netfilter.nf_conntrack_max`, default `65536`, 8192..1048576) and
  `RELAY_CONNTRACK_TCP_ESTABLISHED_TIMEOUT` (`net.netfilter.nf_conntrack_tcp_timeout_established`,
  default `86400` s, 300..432000), validated like the ports (exit `3`). `vpn-relay-apply apply`
  now renders `/etc/sysctl.d/90-vpn-relay.conf` whole (`ip_forward` + both values, atomic) and
  sets all three with `sysctl -w` after `nft -f`, reading each back (procps can exit 0 on a write
  that did not take); with `nf_conntrack_max` absent it runs `modprobe nf_conntrack` once and
  retries, otherwise exits `7`. `systemd-sysctl` applies the file at boot before nf_conntrack is
  loaded and skips those keys, so `apply` sets them on every start. `check` compares both values
  with `.env` (new exit code `15`) and warns — without failing — when
  `net.netfilter.nf_conntrack_count` is above 80 % of the max (`/proc/net/stat/nf_conntrack` is
  not used: the relay's 6.8 kernel does not have it). On a relay `deploy.sh` snapshots the
  runtime conntrack values in Phase 1 and the rollback restores them (read back, like
  `ip_forward` now). The first deploy of this on an existing relay shows `15` in Phase 1's live
  check instead of PASS (the relay still runs the kernel's values); Phase 2 sets them.

- **Host role `NODE_ROLE=relay`: the L4 relay is deployed from this repository with the same
  `scripts/redeploy.sh` (docs/relay.md#the-relay-host-node_rolerelay).** `NODE_ROLE` in
  `/opt/vpn-service/.env` is `main` (default — also when absent; the main deploy is unchanged
  in every step) or `relay`; any other value is refused before anything changes, and so is a
  host whose services contradict its role (`relay` with `vpn-bot`/`xray` active, `main` with
  `vpn-relay` active and no `vpn-bot` unit). A relay runs no bot, DB, Xray, AmneziaWG, WARP or
  Telegram; its `.env` is `deploy/relay/relay.env.example` (`RELAY_UPSTREAM_IPV4`,
  `RELAY_FORWARD_TCP_PORTS`/`_UDP_PORTS` default `443`, optional `RELAY_WAN_IFACE` — default:
  the IPv4 default-route interface — and `RELAY_CHECK_SNI`). The new helper
  `scripts/vpn-relay-apply` (`apply | check [--dry-run] | show`, distinct exit codes) renders
  table `ip vpnrelay` — DNAT tcp/udp per port 1:1 to the upstream, masquerade, MSS clamp,
  forward policy drop except DNAT'ed flows, never an input/output hook — and applies it in one
  atomic `nft -f`, then `net.ipv4.ip_forward=1`; for 443/443 the render is byte-identical to the
  hand-made relay's `/etc/vpn-relay.nft`. `deploy/relay/vpn-relay.service` runs it. On a relay
  `deploy.sh` runs the same test gate, renders from `.env` in Phase 1, then backs up the live
  table + helper + unit + sysctl file, installs the helper (`OUT_OF_REPO_HELPERS` entries now
  carry an optional role field, default `main`) and the unit verbatim, enables and restarts it
  and verifies with `vpn-relay-apply check`; any failure restores the files, the saved table,
  the unit's enabled/active state and `ip_forward`. The hand-installed unit is the expected
  first transition, not drift; `/etc/vpn-relay.nft` is renamed to `.pre-repo.<ts>` after the
  first successful deploy. Forwarding the subscription port (2096) through a relay is described,
  not implemented.

- **Relays are managed from the admin panel instead of `.env` (`relays` table, schema
  v38, docs/relay.md).** SUPERADMIN → «🛰 Управлять relay»: a list (label, name, host,
  on/off, «в подписках», active keys, latest health probe), a card per relay (edit host /
  source IPs / label / note, switch it or its subscription membership on/off, «Проверить
  сейчас», delete) and an «Добавить relay» wizard (name → host → source IPs → label →
  confirmation). Input is validated by the same functions the `.env` loader used, every
  change is audited with before/after values, and it takes effect on the next rendered
  link: the bot's in-memory snapshot is replaced on every write, and
  `vpn-bot-subscription` reads the table on every request, so no restart is needed.
  **Several relays** are supported: the create wizard offers «Напрямую» plus «Через
  <label>» per enabled relay, new all-in-one bundles get a member group per relay that is
  enabled and «в подписках» (direct members first, then relay #1, relay #2, … by
  `relays.id`), and a relay key's name carries its relay's label
  (`<label>_<relay label>_<flag|circle>`). A relay's `name` (the `vpn_keys.relay` value)
  never changes and a name still carried by any key cannot be reused. Deleting a relay
  with keys removes each key through the key's normal delete path (a bundle child goes,
  its bundle stays), stops at the first failure with a report, and continues on retry; or
  the relay can be switched off instead. The health monitor is one loop with an
  independent latch per relay, alerts name the relay's label/name/host, and anomaly
  detection re-reads the source IPs of every relay (switched-off ones included) at the
  start of each cycle.

- **Relay mode — keys «через relay» (`RELAY_*`, docs/relay.md).** An L4 relay (a RU VPS
  that DNATs TCP+UDP/443 to the main server) is a second entry point. Relay is an
  **attribute of a key** (`vpn_keys.relay`, schema v37), not a new key type or transport: a
  relay key is an ordinary key on the same inbounds with its own uuid/secret/label and the
  usual `xray_tcp_*` / `xray_http_*` / `hy2_*` prefix, so `hy2_auth`, Xray reconciliation and
  traffic stats are untouched. Its link differs from a direct key's only by the host
  (`RELAY_HOST`) and `_relay` in the name. While `RELAY_ENABLED=true` the create wizard
  (user and admin) asks «Подключение: напрямую / через relay» for VLESS and Hysteria2. A key
  whose relay is not the enabled `RELAY_NAME` is refused with a clear error
  (`RelayUnavailable`) — never silently pointed at the main host. Anomaly detection ignores
  `RELAY_SOURCE_IPS` (relayed traffic is IP-blind by design), and a background monitor
  (`RELAY_HEALTH_INTERVAL`, TCP + verified TLS handshake to `RELAY_HOST:XRAY_PUBLIC_PORT`)
  alerts admins once when the relay goes down and once when it is back.
- **Two kinds of All-in-One — basic and extended (`key_bundles.kind`, schema v37).**
  *Basic*: VLESS (TCP) + Hysteria2, named like standalone keys (`<label>[_relay]_🇫🇮`), no
  circles and no circles hint. *Extended*: the current five members with the
  `<label>[_relay]_<circle>` names and the hint. With the relay enabled each kind also gets a
  relay copy of every member (4 / 10 keys), served after all direct members; a relay member
  carries its direct twin's circle. The kind is chosen in the create wizard; only the admin
  reconcile below can change it later. Every existing bundle is `extended` and renders exactly
  as before until that reconcile is run.
- `SERVER_FLAG_EMOJI` — the flag used in standalone and basic-subscription names.
- **Bringing existing All-in-One bundles in line — admin panel → «🔗 All-in-One»
  (superadmin only, shown while `SUBSCRIPTION_ENABLED=true`).** Two bulk operations over every
  active bundle: «Перевести все подписки в базовый вид» (target kind `basic`) and «Дополнить все
  подписки по текущим настройкам» (kind unchanged — e.g. adds the members through a relay
  after it was added or put «в подписки»). The target is exactly what creating a bundle would give
  now (`bundle_composition` + the same backend-enabled filter). Each starts with a dry run
  («bundles N, keys to create X, to delete Y», skipped bundles with reasons) and changes nothing
  until confirmed; the run goes bundle by bundle in a background task with a progress message
  edited at most every 3 s, and one bundle's error does not stop the others.
  - Per bundle (`KeyBundleService.reconcile_composition`): missing members are created through
    the ordinary per-protocol create path for the owner, with the bundle's note, the children's
    shared `expires_at` and the existing VLESS fingerprint, and attached; children outside the
    target are deleted through the same path bundle deletion uses (backend client, traffic
    archive, audit). Creates first — any failure rolls back what this call created and leaves
    the bundle unchanged; then deletes — a failure stops part-way and a re-run finishes it; then
    the kind (`KeyBundleRepository.set_kind`). **The subscription token does not change.** A
    bundle already in shape is a no-op; one bundle-level audit record per changed bundle. A
    child whose removal did not finish (`delete_failed` / `pending_delete`, e.g. after a failed
    rollback) is always removed, so it never blocks the retry.
  - Bot shutdown waits (up to 60 s) for a running bulk run to finish the bundle it is on before
    the database and the bot session close; the bundles not reached are reported and a re-run
    picks them up.
  - A bundle is skipped untouched, with the reason, when two active children share a member
    slot, the children's expiry dates differ, a member child is not active, no child is active,
    the expiry has passed, or a backend the change touches is degraded. Only `active` bundles
    are processed.
  - **Switching to basic deletes the VLESS (HTTP) children** of every extended bundle. Every
    VLESS key created or deleted is one Xray config apply (one restart with
    `XRAY_APPLY_MODE=restart`).


- **Opt-in rotation of REALITY spiderX (`spx`) for the VLESS children of an All-in-One
  subscription — `XRAY_SPIDER_X_ROTATION_HOURS`.** Default `0` is off and **byte-for-byte
  the current output**: every link carries its stored `vpn_keys.spider_x`, and the bot does
  not even run the one extra query this adds. With e.g. `24` and a non-empty
  `XRAY_SPIDER_X_POOL`, each bundle child's `spx` walks the pool one entry per day. The walk
  is a pure function (`utils.spider_x.rotating_spider_x`) of the key UUID, the pool, the
  period and the unix time, built from SHA-256 only — never `hash()` (salted per process)
  and never `random` — because the subscription endpoint and the bot are separate processes
  and must agree to the second. Each key has its own order through the pool, its own start
  and its own switch second (`phase`), so a subscription's keys do not all flip at midnight;
  two adjacent periods never repeat a value, and any `len(pool)` consecutive periods cover
  the whole pool.
  - **Who rotates is decided by what is being rendered, not by a key field.** The
    subscription renderer knows every key it serves is a bundle child and says so to the
    link builder explicitly. A bundle child can also be shown on its own — the admin's view
    of a user's keys lists children (and a hand-made `key:show` / `trial:show` callback can
    reach one) — so that «Config» screen asks the database whether a bundle owns the row
    (`VpnKeyRepository.is_bundle_member`, the positive form of the same anti-join the key
    list hides children with — **not** `bundle_id IS NOT NULL`, which cannot tell a
    standalone key from a child whose attach never ran) and goes through the same seam, so
    its text and its QR match the subscription at the same second. Both are rendered at one
    pinned instant, so they cannot land on opposite sides of a switch. The duplicate-send
    guard now remembers a SHA-256 of what the QR encodes (never the link itself), so
    reopening «Config» after the child's `spx` switched replaces the old QR instead of
    leaving it under the new text; reopening within the same period still sends nothing
    twice.
  - **Nothing is stored and nothing runs in the background**: no DB write, no schema change,
    no task. `vpn_keys.spider_x` keeps both of its jobs — the value with rotation off, and
    the only value a standalone key ever carries. Standalone keys, Hysteria2, AmneziaWG,
    `pick_spider_x`, the xray `config.json` and the subscription headers are untouched.
  - The time comes from an injectable clock (`time.time` by default) on `XrayService`, on
    `render_subscription` and on the endpoint app, so tests freeze it. The value range is
    `0`–`720`; anything else, or a non-integer, refuses to start.

- **A QR code of the config — for every key type and for the All-in-One subscription.**
  «Конфиг» used to hand out a file only for AmneziaWG; VLESS, Hysteria2 and the
  subscription gave you a link to copy by hand off a phone screen, which is the one place
  a mistyped credential is silent — it fails later as "no connection", never as an error.
  Every type now also gets a scannable QR, with no caption and no accompanying text, image
  only. What it encodes is verbatim what a client needs: the AmneziaWG `.conf` body, the
  `vless://` / `hysteria2://` URI, the subscription URL. **No link format and no `.conf`
  byte changed** — the QR is added alongside what was already sent.
  - It lives exactly as long as the AWG config file always did, through the *same*
    mechanism rather than a parallel one: `remember_config_document` /
    `config_document_present` / `discard_config_document`, keyed on the same FSM entries,
    removed by the same `ConfigDocumentCleanupMiddleware` trigger — your next tap on
    anything that is not a «Конфиг» button. No timer and no TTL is involved, and none was
    introduced. For AmneziaWG the file and the QR are now remembered as one unit and
    vanish together; a QR outliving the config it encodes is the split-brain that tracking
    exists to prevent.
  - The tracked state gained a `kind` discriminator (`key` / `bundle`). Keys and bundles
    number out of independent id spaces, so key #10 and bundle #10 both exist, and without
    it a tracked key config would make the subscription screen's «Конфиг» believe its own
    config was already on screen and silently send nothing.
  - Overflow **raises instead of truncating**: a QR that scans into half a config is worse
    than no QR at all. At the error-correction level used here the ceiling is 2330 bytes,
    and the real payloads sit far below it — an AWG `.conf` around 460 bytes (version 17 of
    40), a VLESS XHTTP URI ~250, Hysteria2 ~90, a subscription URL ~75. The subscription QR
    is the URL and never the aggregated body behind it, so a bundle with twenty children
    encodes the same short string as one with a single child. Rendering happens in memory;
    no temp file ever holds a credential, and no payload is ever logged.
  - All five paths that hand you a config now behave identically — «Конфиг», the
    subscription's «Конфиг», the trial reveal, the create wizard and the admin issue flow —
    so a protocol cannot end up with a QR on one screen and none on another.

- **A third off-site backup artifact: host-level state (#298).** The database snapshot and
  the recovery bundle together still left the host itself uncovered, so a rebuild on new
  hosting would have come up without the pieces that cannot be reissued: `/root/.acme.sh`
  (whose `account.conf` holds the DNS-API token — without it the certificate can never be
  renewed and in 90 days TLS dies for both Hysteria2 and the nginx decoy REALITY points
  at), `/etc/nginx/*` (the repo ships no template; both loopback server blocks exist only
  on the live host), `/etc/systemd/system` including the `*.wants` enablement symlinks —
  the only record of what is switched on — plus `/etc/danted.conf`, `/etc/sysctl.d`, the
  ufw user rules, the fail2ban jail, crontabs, and `/etc/passwd` + `/etc/group` (firewall
  rules match traffic by numeric uid, so drifted UIDs silently misroute). It is a wrapper
  around the existing chat delivery, not a second one: same loop, same Fernet key, same
  30-day decrypt TTL, same send path, and the two existing artifacts are pinned unchanged
  by a regression test. Symlinks are stored as their target rather than duplicating content
  per `*.wants` entry; SSH host private keys are excluded by policy but still **named** in
  the manifest, because an omission nobody can see is the failure this bundle exists to
  prevent; per-file and total ceilings set `truncated=true` rather than quietly producing a
  short bundle. `ProtectHome` also flips from `true` to read-only in the unit — under
  `true` systemd masks `/root` with an empty tmpfs, so the single most critical path would
  have been recorded as skipped while the bundle still reported success.

- **`/etc/hysteria/config.yaml` is gated like the other two data-plane configs (#297).**
  It had no gate at all, which is why the tracked file could sit on a masquerade layout the
  host stopped using without anything noticing. It is compared **in full** — unlike
  `config.json` and `awg0.conf` nothing in it is bot-written runtime state, so every key is
  operator structure and any difference is a finding — and Phase 1 prints the repair route
  that can actually touch it (`install-config.sh`, a whole-file install, not the merge that
  fixes Xray). YAML is compared as parsed data, so key order, indentation, quoting and
  comments are invisible and the tracked file can carry its rationale in comments with no
  false drift. PyYAML is not a project dependency and Phase 1 runs under the system
  `python3`, so if it is missing this one backend reports a loud SKIPPED naming
  `python3-yaml` as the fix and the other two are still checked — deliberately not fatal,
  since turning a missing optional module into a failed deploy would be a regression for a
  file that had no gate before. Unparseable YAML still fails closed, same as broken JSON.

- **Structural sync for the co-owned Xray and AmneziaWG configs (#296).** Hysteria2 had a
  tracked, installable config; Xray and AmneziaWG did not — not an oversight but a
  consequence of who writes the file at runtime. `config.json` and `awg0.conf` are
  **co-owned**: the bot rewrites them on every key issue/revoke and peer insert/remove, so
  a `cp` from the repo would delete every live client and peer. What the repo can track is
  their *structure*, with every bot-owned region left empty —
  `deploy/xray/config.skeleton.json` and `deploy/awg/awg0.conf.example`, placeholders
  instead of values — and `deploy/backend-config-sync.py` works despite the co-ownership
  because both bot-owned regions are precisely delimited. `check` is a read-only structural
  comparison that excludes them (placeholders match any value, inbounds match by tag rather
  than position, an undeployed backend is not drift); `install-xray` is a **merge, not a
  copy** — the skeleton supplies structure while the live file supplies clients, shortIds,
  `sendThrough` and every operator secret — and it refuses before touching anything if the
  live config is absent or has no clients list, if a placeholder resolves from neither
  `.env` nor the live value, if the merged client count changed, or if `xray run -test`
  rejects the result. It never restarts xray. AmneziaWG gets no installer on purpose:
  `[Interface]` is entirely operator-owned and every value in it is a secret or part of the
  obfuscation fingerprint, so there is nothing to merge. Drift stops the deploy;
  `ALLOW_BACKEND_CONFIG_DRIFT=1` continues past it, but an *unparseable* config is
  deliberately not waivable — that is a broken data plane, not drift. The tests drive the
  real adapters, so a writer that moves a client list or renames a peer marker fails the
  suite instead of production.

- **The units, hooks and configs that only existed on the deployed host are now tracked
  (#295).** A read-only audit of the host against this checkout found things the bot
  depends on with no representation here at all — not a file, not an `.example`, not a
  documented step — so a rebuilt or migrated host had nothing to restore them from.
  - `deploy/vpnbot-hy2-warp-mark.service`: active on the host and listed in
    `deploy/managed-units.list`, yet the unit file itself was untracked, so the manifest
    watched a unit nobody could reinstall.
  - `deploy/vpn-bot-acme-reload.sh`: the tracked, parameterised form of acme.sh's
    `--reloadcmd` fan-out, which existed only as a hand-written `/usr/local/sbin` script —
    and that script restarted `hysteria-server` but never `vpn-bot-subscription`, which
    terminates TLS itself and reads the key **once** at start-up, so after every renewal it
    kept serving the previous certificate until something unrelated restarted it. Every
    path and unit name is an env var with a default, and `--dry-run` makes it verifiable
    without waiting for a renewal.
  - `deploy/danted.conf.example`: the shape of the hand-maintained `/etc/danted.conf`, with
    placeholders. It stays outside auto-deploy on purpose — the bot owns SOCKS5 *users*,
    never the daemon config.
  - `deploy/vpn-bot-decoy-freshen.sh`: the tracked form of the cron job that keeps both
    data planes answering a probe with the same static site. This also corrects the docs —
    the masquerade directory is not "populated by hand" as they claimed, it is mirrored
    from the nginx docroot.
  - Three repo/host divergences that must **not** be auto-fixed are now recorded rather
    than merely known: the legacy `vpnbot-hy2-auth.service` spelling, a pre-existing
    host's `--reloadcmd` possibly still pointing at the untracked script, and Xray's
    `10-donot_touch_single_conf.conf` drop-in — without which the bot rewrites
    `config.json` correctly and the daemon ignores it, so revokes look successful and
    change nothing.

### Changed

- **Relays: ONE model, ONE service, ONE screen (docs/relay.md, schema v44).** The two relay sections —
  «🛰 Управлять relay» (`relays`, `services/relay_management.py`) and «Мастер настройки → Relay»
  (`relay_agents`, `services/relay_agents.py`) — did not see each other: the legacy relay `ru1` existed
  only in the first, and pairing the same VPS would have made a second relay with a new label. Now the
  agent is a **property of the relay** («how it is managed»), not an entity: **migration v44** moves the
  agent columns into `relays` as NULLable (`ssh_host`, `ssh_port`, `host_key`, `target_host`, `tcp_ports`,
  `udp_ports`, `agent_version`, `agent_paired_at`, `agent_status_json`, `agent_status_at`; «has an agent» =
  `ssh_host IS NOT NULL`), copies every `relay_agents` row onto its relay and drops `relay_agents`;
  `relay_pairings` gets `kind` ('new' | 'attach') and `relay_host`. Nothing else about a relay row or a
  key changes (the production snapshot — ru1 with 13 keys — and one with an agent are tested value by
  value). **One service** `services/relays.py` (`RelayService`, one lock; a long agent call marks only its
  relay busy) replaces both; `bot/container.py` has one field. **One screen**: admin panel → «🛰 Relay» lists
  every relay (name, host, on/off, «в подписках», keys, health, «агент vX» / «⚠️ без агента»); a relay's page
  has the common actions (on/off, «в подписках», rename, the host for links, source IPs, note, check,
  delete) and the agent block (connect / status / update / ports and target / disconnect). The wizard's
  «🛰 Relay» opens the same screen. One intro text instead of two.
- **«🔗 Подключить агент (ключи не меняются)» on a relay without one.** A pairing code for that relay — no
  name asked; completing it writes ONLY the agent columns (name, label, host, keys and links untouched),
  only after the SSH address proves to be the same server (the relay's host, inside its source IPs, or the
  address its host resolves to — otherwise «это другой сервер»), and `source_ips` only grows by the
  addresses the agent reports. One transaction: any failure leaves the relay exactly as it was.
  «🔌 Отключить агент» clears the agent columns (optionally with `uninstall` on the relay); the relay and
  its keys stay.
- **«➕ Добавить relay» is the only way to create a relay**: name, the PUBLIC host for links (a DNS name; an
  IPv4 address is accepted with the warning that a burned IP has to be changed at every client) and the
  main server's name, then the pairing code. The SSH address is stored apart from `relay.host` (before,
  a paired relay's links pointed at the SSH address). The manual add form without an agent is gone; a
  relay without an agent keeps working and is shown with the hint to connect one.
- **Deleting a relay with an agent runs `uninstall` on the relay first** (no DNAT to this server is left
  behind), then the row — with or without keys as before; a relay that does not answer offers «Удалить
  только запись». Deleting a relay cancels its waiting attach code.
- **One health verdict per relay**: the TLS (and QUIC) probe through the relay plus, for a relay with an
  agent, its `status` over SSH — 🟢 ok / 🟡 traffic passes, the agent does not / 🔴 traffic fails; one icon
  and one reason line on the list and the page, one latch and **one alert per change** (traffic and the
  agent failing together are one 🔴, never two messages).
- **Every change of a relay asks for the TOTP code** (when TOTP is on) and is audited — on/off, «в
  подписках», every edit, delete, add, attach, connect, update, ports/target, disconnect; new dangerous
  actions `relay_edit`, `relay_delete`, `relay_connect`, `relay_detach`. Typed steps re-check the elevation.
- **Buttons of both former sections still in the chat history** (`wrl:*`, the old manual add steps) lead to
  the new screen — a relay's page, a code, or the list — never to an error, and never change anything.

- **`ADMIN_IDS` may be empty.** An empty or unset value no longer stops the bot; the placeholder
  from `.env.example` is still refused. With no superadmin anywhere and no pending claim the bot
  logs a loud `NO SUPERADMIN` warning at startup.
- **Schema v41**: table `claimed_superadmins`. Snapshot `tests/schema_snapshots/v40.sql` added.

- **Host invariants: the SSH port is judged from `SSH_PORT`, not from a fixed line.** The
  `invariants.list` lines `main|unit-prop:ssh.socket:Listen|-|~54321` and
  `relay|unit-prop:ssh.socket:Listen|-|~22` are gone — a fixed port contradicts `SSH_PORT` during
  and after a migration; family `ssh-port` of `vpn-bot-host-check` replaces them
  (docs/host-state.md#the-ssh-port). The relay's ssh.socket override and the Port drop-in are new
  registry entries of the relay role.

- **`deploy.sh` stops on a host value that is not in effect.** Phase 1 prints a «Host
  invariants» section: BEATEN and MISMATCH, and a LATENT on an sshd auth key
  (`PasswordAuthentication`, `KbdInteractiveAuthentication`, `PermitRootLogin`,
  `PermitEmptyPasswords`, `PubkeyAuthentication`, `AuthenticationMethods`) not listed in
  `deploy/host/accepted-overrides.list`, stop the deploy before any mutation (`PHASE1_ONLY=1`
  reports them); other LATENTs and WARNs are reported. Phase 2 runs the check again after the
  host files are installed and rolls back on BEATEN/MISMATCH. Both reports carry the rows. No
  new `ALLOW_*` knob. `deploy.sh` is shellcheck-clean.

- **Coverage gate raised and split per layer.** The overall branch-coverage floor goes from
  `--cov-fail-under=62` to `71`, and CI now also fails on a drop in any one layer
  (`repositories/`, `warp/`, `services/`, `adapters/`) through `coverage report --include=...
  --fail-under=N` steps, so a layer can no longer lose its tests behind gains elsewhere. New
  hermetic tests cover the WARP manager state machine (start/stop/install/rollback, lock
  serialisation), `ShellRunner` (timeouts, exit codes, decoding, redaction), the SOCKS5 and
  trial-access services, the proxy/WARP/traffic repositories, every refusal branch of the root
  helpers `vpn-bot-{awg,xray,mtproxy}-apply` and `vpn-bot-socks5-user`, and a row-by-row
  upgrade check of every schema snapshot (v29–v39) on a populated database. These tests found
  that `ShellRunner` truncated output before redacting it (fixed, see Security).
- **Admin panel regrouped (admin-panel audit, 2026-11).** The root is five sections instead of
  eighteen buttons in one column: «👥 Люди и доступ» (requests, trials, users), «📊 Мониторинг»
  (dashboard, server status, key stats, proxy, diagnostics, action log), «📢 Рассылки»
  (announcement, unfinished broadcasts), «🧩 Протоколы и маршрутизация» (modules, relays,
  All-in-One, WARP) and «🛠 Обслуживание» (maintenance, DB backup), plus a shortcut row
  «⏳ Заявки: N · 🧪 Пробные: M» while a queue is not empty. Every screen keeps its callback, so
  keyboards left in chat history keep working; «Назад» of each screen goes to its section. The
  dashboard links to requests, trials, diagnostics and the log. The users list has
  «🔎 Найти пользователя» (Telegram id or username); the separate «Выдать ключ пользователю» list
  is gone — a key is issued from the user's card (`admin:issue`/`admin:issuepage:N` now open the
  users list).
- **Confirmations for actions with a wide effect.** Ending maintenance (it notifies every user),
  sending/continuing/retrying/cancelling a broadcast batch, turning WARP routing off, restarting it
  and flipping the kill-switch, switching a relay off or out of subscriptions while keys use it,
  giving/taking the moderator role, resetting a trial and the DB backup now ask first. The old
  one-tap callbacks open the confirmation; the action runs on `…:ok`.
- **The dashboard, the proxy screen and the diagnostics are localized** (they were hard-coded in
  Russian/English). Russian texts are unchanged.

- **Hysteria2: BBR `conservative` profile.** `deploy/hysteria/config.yaml` gains a top-level
  `congestion: {type: bbr, bbrProfile: conservative}`. It is server-local (not negotiated, not in
  the `hysteria2://` link) and only shapes the client's download while that direction is not on
  Brutal; a client that sets its own `bandwidth` is unaffected. Needs hysteria >= v2.8.0; roll
  back with `bbrProfile: standard`. See docs/hysteria.md → Congestion control.
- **Hysteria2: the per-client Brutal ceiling is 75/75 mbps (was 95/95).** `bandwidth.up` and
  `bandwidth.down` in `deploy/hysteria/config.yaml`; `ignoreClientBandwidth` is still not set. The
  ceiling applies only to clients on Brutal (those that declare their own `bandwidth`) — it has
  no effect on BBR/Reno, so default clients are not capped at 75 mbps.
- **The system bundle covers the rest of the managed host state.** `DEFAULT_OFFSITE_SYSTEM_PATHS`
  takes all of `/etc/systemd` instead of `/etc/systemd/system` + `journald.conf`, so the
  `journald.conf.d/` and `networkd.conf.d/` drop-ins from host state as code (#313), `network/`
  and any later `*.conf.d` are included; every crontab under `/var/spool/cron/crontabs` instead
  of root's alone; and adds `/etc/cron.d`, `/etc/logrotate.d`, `/etc/sudoers.d` (the rules
  non-root helper mode runs on) and `/var/www` — the REALITY decoy root, which used to depend on
  `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` being set (a byte-different decoy breaks selfsteal, and a
  forgotten variable was a silent gap). `_EXTRA_PATHS` remains for a decoy outside `/var/www`.
  docs/host-state.md gains an *Offsite backup* column naming what carries each host file.

- **`deploy/vpn-bot-acme-reload.sh` matches the host it replaces.** Installed by the deploy as
  `/usr/local/sbin/acme-reload.sh` (the path acme.sh's `Le_ReloadCmd` already names) instead of
  being run out of the checkout — on hosts that have `/etc/vpn-bot/tls/fullchain.pem` only
  (`when=`), so a host without subscription/Hysteria2 TLS is not blocked by its `--dry-run`.
  No `set -e` any more: a failed step (an nginx reload) no longer ends the hook before the other
  consumers are reloaded — every step runs and the hook exits 1 at the end, as the hand-written
  predecessor did. Hysteria2's cert and key are staged under temporary names and moved into
  place together; if either copy fails, the old pair stays and `hysteria-server` is NOT
  restarted (a restart would stop the daemon still serving the old pair). `vpn-bot-subscription` is
  **try-restarted** (a stopped endpoint stays stopped). Ownership defaults now reproduce the main
  server instead of changing it: `/etc/vpn-bot/tls` `root:root 0755` (was `root:vpn-bot 0750`),
  `fullchain.pem` and `privkey.pem` `root:vpn-bot 0640` (fullchain was `0644`), `cert.pem`
  untouched. docs/subscription.md updated to match.
- **The MTProxy drop-in left the unit-drift gate**: it is a host file now (installed, not just
  reported), and the gate no longer stops a deploy over it.
- **The networkd drop-in is no longer an "install by hand" hint** in the Phase 1 report; Phase 2
  installs it (it still takes effect only at networkd's next start).

- **User texts follow protocol availability, not only the backends.** A protocol switched off
  in `.env` (`XRAY_XHTTP_ENABLED`, `HYSTERIA2_ENABLED`, `SOCKS5_ENABLED`, `MTPROTO_ENABLED`) or
  with the module toggle in the admin panel is no longer described, compared with,
  recommended or mentioned as "not included" anywhere a user looks: FAQ («Как подключиться?»,
  «Какой протокол выбрать?», «Почему не работает?», fingerprint, proxy, security, support —
  the MTU, fingerprint and proxy topics disappear with their protocol), the «Создать ключ»
  menu and the «Отмена» back into it, the trial protocol menu, the All-in-One wizard (the
  AmneziaWG notice with «✅ Понятно» is shown only while AmneziaWG is offered; without it the
  wizard opens on the kind step; the kind descriptions are built from the composition
  filtered by availability, and «Расширенная» is hidden while it would equal «Базовая»),
  the bundle screens, the personal cabinet's key breakdown and the proxy stats note. All-in-One
  is offered only while `SUBSCRIPTION_ENABLED` is on and the subscription would hold at least
  one key. Availability is read at render time from one place
  (`services/protocol_availability.py`), so a toggle takes effect on the next screen without a
  restart. With every protocol on, every text is byte-identical to before. Admin screens are
  unchanged on purpose. The «Отмена» path back into «Создать ключ» no longer shows Xray and
  AmneziaWG while they are switched off.

- **Basic subscription: the Hysteria2 entry's name ends with `(alt.)`.** It is glued on
  right after the server flag, with no space or underscore — `hy2_x7k2p_🇫🇮(alt.)`, and the
  same for a relay copy (`hy2_x7k2p_relay🇫🇮(alt.)` with the default relay label). VLESS (TCP)
  in a basic subscription, every standalone key and every extended-subscription entry are
  named as before; the stored `email_label` is untouched. Clients show the new name after the
  next subscription refresh.
  The kind-choice screen now says «Hysteria2 (как альтернатива)» for the basic kind and
  «три специальных профиля VLESS (HTTP)» for the extended one.

- **A relay's label (the marker in key names) takes emoji and any characters, and is glued to
  the flag.** «✏️ Метка» and the «Добавить relay» wizard now accept 1–16 characters on one
  line with no control characters — `🇷🇺➜`, `➜`, `ru_`, `Москва` — instead of
  `^[a-z0-9-]{1,16}$`. The name no longer puts `_` between the relay's label and the
  flag/circle: `<label>_<relay label><flag|circle>`, so the label `🇷🇺➜` gives
  `xray_tcp_ab12c_🇷🇺➜🇫🇮` (extended subscription: `…_🇷🇺➜🟢`). A separator, if wanted, is part
  of the label (`ru_` gives `…_ru_🇫🇮`). **Existing relay keys change their name**: with an
  unchanged label `relay` the name reads `xray_tcp_ab12c_relay🇫🇮`; subscriptions pick it up on
  the next fetch, standalone links after re-import. Direct keys are unchanged
  (`<label>_<flag>`). The wizard's error replies now HTML-escape the value they echo back, so
  a typed `<`/`&` no longer makes Telegram refuse the reply.

- **`RELAY_ENABLED` / `RELAY_NAME` / `RELAY_HOST` / `RELAY_SOURCE_IPS` are no longer a
  source of truth.** On bot startup, if the `relays` table is empty and `.env` has
  `RELAY_ENABLED=true` with a host and source IPs, that relay is seeded once (name
  `RELAY_NAME`, default `ru1`; label `relay`) and an INFO line says so; in every other case
  any of them being set logs `WARNING RELAY_* в .env игнорируются: relay управляется из
  админки`. They are still parsed strictly (garbage fails startup with `SettingsError`).
  `RELAY_HEALTH_INTERVAL` and `SERVER_FLAG_EMOJI` stay in `.env`.

- **The display name (remark, the link's `#fragment`) of EVERY standalone key changes:**
  it now ends with the server flag, `<label>_<SERVER_FLAG_EMOJI>` (default `🇫🇮`) —
  `xray_tcp_ab12c_🇫🇮`, `hy2_x7k2p_🇫🇮`. Nothing else in a direct key's link changes (host,
  port, REALITY/XHTTP parameters, `spx`, Hysteria2 `sni` are byte-for-byte the same) and
  the stored `email_label` is untouched, so existing links keep connecting. **Users see the
  new name only after re-importing the link** (the bot's «Config» screen / QR). The names
  inside existing (extended) subscriptions are unchanged: `<label>_<circle>`.

- **Hysteria2's masquerade is `type: proxy`, not `type: file` (#297).** The host had been
  serving `proxy` for a while and the host is right: it reverse-proxies the same loopback
  HTTPS listener Xray REALITY falls back to on TCP/443, so both data planes answer a probe
  out of **one** docroot. `type: file` needs that docroot mirrored into a second directory
  and re-mirrored on every edit, and a stale second copy is exactly the fingerprint a decoy
  exists to remove. The decoy-freshen job became layout-aware to match: it reads the
  declared layout and skips the mirror under `proxy`, still mirrors under legacy `file`,
  and skips *with a reason* when the config is absent or unreadable — mirroring on a guess
  is what writes the stale copy. Takes effect on the next `systemctl restart
  hysteria-server`.

- **FAQ wording (#293).** "1 key = 1 device" reads "1 key → 1 device" everywhere (banner,
  button and answer), and the answer now says outright that one device may hold several
  keys at once — that is expected, not a violation. The recommendation to change the
  fingerprint of an existing Xray key while troubleshooting is **gone**: it can make things
  worse, so the advice is now to update the app, switch transport or protocol, and pick the
  Firefox/Edge fingerprint when creating new keys. The Xray and Hysteria2 recommended-app
  lines are merged into one, and the All-in-One key is named as the most convenient option
  wherever the FAQ suggests keeping several keys for diversification — while stating that
  All-in-One covers Xray and Hysteria2 only, since a WireGuard config cannot ride a v2ray
  subscription link.

- **`show_key_config` answers each callback query exactly once.** It used to answer in
  three places depending on the protocol branch, which meant the "config already sent"
  notice could only ever reach you for AmneziaWG — a query is answerable once, so that
  notice has to *be* the acknowledgement rather than follow it. Two intended consequences:
  the duplicate-press notice now works for every type, and AmneziaWG's acknowledgement goes
  out before its config read, which is the ordering the URI protocols always had.

- **New runtime dependencies: `qrcode` 8.2 and `pillow` 12.3.0**, both hash-pinned in the
  constraints set. Pillow is held at the newest release deliberately: it decodes untrusted
  image formats in C and ships advisories at a steady clip — 11.3.0 carries 25 that
  `make audit` fails on — so an older pin breaks the dependency-audit job even though this
  bot only ever *writes* PNGs. The QR round-trip tests add **no** dependency: they decode
  the rendered PNG with a from-the-spec decoder kept in `tests/`, because `pyzbar` would
  need `libzbar0` and therefore a new apt step in a workflow that runs only
  `pip install --require-hashes`, and `opencv-python-headless` is a 61 MB wheel to check
  one image.

### Removed

- **The legacy `RELAY_*` seed.** `RELAY_ENABLED` / `RELAY_NAME` / `RELAY_HOST` / `RELAY_SOURCE_IPS` are no
  longer read — not even parsed, so a stale or malformed value cannot stop the bot. Left in `.env`, they
  draw ONE startup WARNING («устарели и не читаются — удалите») and a yellow `legacy_env` item in the
  wizard's self-check. `RELAY_HEALTH_INTERVAL` stays.

- `deploy/ufw-subscription.sh` and the deploy's hints to run it: the subscription port is the
  `subscription` row of the UFW module table now. `deploy/helpers/vpn-bot-protocol-uninstall`
  no longer deletes (or, on a rollback, re-adds) UFW rules, and its plan and manifest name none —
  the marker it writes takes the module out of the UFW set and the bot runs
  `vpn-bot-ufw-apply apply` right after: one owner of the firewall rules.

- Text handlers for «🛡 Админ-панель» / «Панель модератора:» typed as a message (the bot sends no
  reply keyboard), and the unused `pagination_keyboard`, `modules_back_keyboard`,
  `proxy_admin_status_text`, `proxy_page_text`, `proxy_entry_text`.

### Fixed

- **The relay deploy installs the relay's whole unit set — it no longer rolls back on its own host invariants
  gate with «FAIL MISMATCH unit vpn-relay-resolve.service / vpn-relay-resolve.timer — the repo installs …, but
  it is not on the host»** (docs/relay.md#the-units-a-relay-deploy-installs). `scripts/install.sh --relay`
  installed `vpn-relay.service` and `vpn-relay-resolve.{service,timer}`, `scripts/vpn-bot-host-check` (role
  relay) expects every `deploy/relay/*.service|*.timer`, but `scripts/deploy.sh` (`NODE_ROLE=relay`) installed
  `vpn-relay.service` only, so on the production relay the gate found the two resolve units missing after
  Phase 2 and rolled the deploy back (correctly; the relay stayed up). **One rule**: `relay_unit_names` —
  every `deploy/relay/*.service` and `*.timer`, never an `*.example.*` — is carried verbatim by all three
  scripts; install.sh fills `RELAY_UNITS` from the checkout instead of a hard-coded list, and enables /
  (re)starts every timer of the set, verifying each is active. **deploy.sh, role relay**: Phase 1 shows every
  unit of the set (`absent` / `synced` / `differs`; `legacy` for the hand-made `vpn-relay.service`) in its log
  and the `CHECK=1` report, with each unit's pre-state; Phase 2 backs up every unit (one not there yet is
  recorded as absent), installs each verbatim (a synced copy is not rewritten), `daemon-reload`, enables
  `vpn-relay.service` and every timer, restarts `vpn-relay.service`, starts a timer that is not active — the
  oneshot a timer runs (`vpn-relay-resolve.service`) is never started by hand. The rollback stops and disables
  a unit that was not installed before (its file removed with the backup's other files), stops / disables a
  timer that was not active / enabled, keeps one that was, and the ROLLBACK REPORT ends with one line per unit
  (now vs before the deploy); DEPLOY OK has a line per unit. The order is unchanged: host invariants after the
  install stays the gate. `vpn-relay-apply resolve` with `RELAY_UPSTREAM_IPV4` (the production relay) was
  already a no-op — it logs «no RELAY_UPSTREAM_HOST … nothing to do» and exits 0 — and is now pinned against
  the shipped `relay.env.example`. **Also**: the «leaving absent» line for an absent `absent-ok` helper said
  «(WARP not deployed here)» for every helper, the relay agent on a relay too; the reason is now the entry's
  own new fifth field in `OUT_OF_REPO_HELPERS` (`<src>|<dst>|<policy>|<role>|<absent-reason>`, read by
  `helper_absent_reason`): «WARP not deployed here» for the WARP helpers, «installed at pairing from the bot —
  there is none before pairing» for `vpn-relay-agent`. The registry parsers (the scan of unaccounted host
  files, `vpn-bot-wizard-selfcheck`, the registry guard test) read the fifth field. **Tests**:
  `tests/test_deploy_relay_units.py` — the three bodies identical and their sets equal (on the repo and on a
  checkout with extra units), the real host check judging exactly that set, no unit of the set named in
  either installer's code, every other service of the set run by a timer of the set; install.sh by the set;
  end to end against the REAL `vpn-bot-host-check` — the production relay (repo `vpn-relay.service`, no
  resolve units) gets them, host invariants clean, DEPLOY OK (against the old deploy.sh the same test fails
  with the production MISMATCH rows), a second deploy all `synced` with no unit file rewritten and no unit
  started, and ANY unit of the set missing after Phase 2 rolls back; the rollback unit by unit; `resolve` a
  no-op with an address upstream; the absent-ok reason per entry, and every absent-ok entry must carry one.

- **The relay agent reads the relay's unit set from the checkout — the same `relay_unit_names` rule as
  deploy.sh, install.sh and the host check — instead of its own list** (docs/relay.md#the-agent-vpn-relay-agent).
  `scripts/vpn-relay-agent` hard-coded `vpn-relay-resolve.{timer,service}` + `vpn-relay.service` for
  `uninstall` and `vpn-relay.service` + `vpn-relay-resolve.timer` for `status`, so a unit added to
  `deploy/relay/` would be installed by deploy/install but never stopped, disabled or removed by `uninstall`,
  and never shown by `status`. Now `checkout_unit_names` is that rule in Python (every
  `/opt/vpn-service/deploy/relay/*.service` and `*.timer`, never an `*.example.*`, no dotfile); `uninstall`
  stops/disables and then removes the whole set in a safe order — **timers first** (none can fire its oneshot
  between the steps), then the oneshots, **`vpn-relay.service` last** (its `ExecStop` removes the tables);
  its step line names the units. `status` reports `vpn-relay.service` and every timer of the set (a oneshot is
  `inactive` between runs; its timer tells). **Without a checkout** (removed, or on a ref without
  `deploy/relay/vpn-relay.service`) the agent does not fall back to a list frozen into it, which would drift
  again. It uses the `vpn-relay.service` / `vpn-relay-<name>.service|.timer` unit files actually present in
  `/etc/systemd/system`, plus `vpn-relay.service`, which is stopped even when its file is gone. A test pins
  that every unit of `deploy/relay/` matches that name pattern. With a checkout, only its set is touched; another
  `vpn-relay*` file is left alone. **Tests** (`tests/test_vpn_relay_agent.py`): the agent's set equals
  deploy.sh's `relay_unit_names` on the repo and on a checkout with an extra timer/service (plus an example, a
  dotfile, a directory and a non-unit); no unit of the set but the data plane named in the agent; the stop
  order; `status` with the extra timer; `uninstall` stops, disables and removes the extra pair, in the order
  timers → services → `vpn-relay.service`, before the tables go; without a checkout, by the files present
  (an unrelated unit file and a drop-in directory untouched).

- **Tests never reach the network; deploy Phase 1 no longer fails on
  `test_built_monitor_alerts_every_admin_once_per_transition` (1 failed / 5109 passed on the host, green in
  CI — the host-leak class of #239/#241/#242/#336), and the suite no longer sends traffic from the production
  host to the production relay.** The test stubbed only `relay_health.tls_probe`; with `HYSTERIA2_ENABLED`
  `build_relay_health_supervisor` wires the real `udp_relay_probe`, whose control step sends QUIC to
  `127.0.0.1:HYSTERIA2_PORT`. In CI nobody answers there (UDP «—»); on the host the live hysteria-server does,
  so the probe went on to the relay host — the test's constant was the real production relay — got through,
  and the recovery said «UDP ✓». **The test** now stubs both probes and runs for both outcomes (UDP not
  judged → «—», UDP through the relay → «✓»), asserting the UDP probe gets `<relay host>, HYSTERIA2_PORT`;
  `test_udp_is_probed_only_with_hysteria2` calls the built UDP probe through stubs; a new
  `test_udp_relay_probe_judges_the_relay_only_after_the_local_control` pins the control step with
  `quic_probe` stubbed. Production code is unchanged. **Test data**: every real host of the project in
  `tests/` (the relay and server domains, the main server's IPv4 in Python tests, the relay fixtures — and the
  relay installer e2e that rewrites them — and the v43 seed) is replaced with RFC 2606 / TEST-NET names (`relay.example.net`, `hy2.example.net`,
  `vpn.example.net`, `203.0.113.43`); the one literal kept is the uninstall helper's own fixed wording,
  matched as text. **Guard** (`tests/conftest.py::_forbid_network`, autouse, first): for every test it wraps
  `socket.socket.connect` / `connect_ex` / `sendto` / `sendmsg`, `socket.getaddrinfo`, `gethostbyname`,
  `gethostbyname_ex` and asyncio's `loop.getaddrinfo` (refused in the task, so the stack is the caller's, not
  the executor thread's); a connection or datagram to a non-loopback address or a lookup of any name but
  `localhost` is RECORDED and refused (`ENETUNREACH` / `EAI_NONAME`, so nothing leaves the box), and the test
  fails on teardown listing call, address, port, thread and stack — the record, not the exception, fails it,
  because the probes swallow every exception. The full suite under the guard has no other violation, so there
  is no opt-out marker; the old version of the test, with the ports below held, fails on it.
  `tests/test_network_guard.py` covers each entry point, IPv6 and v4-mapped addresses, a probe that swallows
  the refusal, what stays allowed (loopback, the unspecified address, AF_UNIX, IP literals in
  `getaddrinfo`) and, in a child pytest, the teardown failure itself. **CI `tests-host-like`** now holds the
  production host's ports on loopback before pytest (`tests/host_like_ports.py`, run as root): UDP 443
  answers QUIC with a version negotiation exactly as quic-go does (the step checks
  `quic_probe("127.0.0.1", 443)` succeeds), TCP 443, 2096, 8443, 8444, 8445, 8888, 9999, 10085, 31337 and
  54321 accept (HTTP → `503`); every connection and datagram is logged and printed when the job fails (a full
  run with them held: no test reaches any of them).
  `tests/test_host_like_ports.py` checks the stub against the production probe on ephemeral ports and that
  every port `.env.example` names is held. CONTRIBUTING.md: «No network from a test».

- **«Самопроверка»: the `warp` item compares intent with fact and no longer shows a false 🔴 «table T has no
  default route — WARP clients have no way out» on a host where WARP split is off on purpose.** `check_warp`
  (`scripts/wizard/vpn-bot-wizard-selfcheck`) accepted only a full tunnel (a default in table T + an `ip rule`
  on it). The production host runs split OFF (`/etc/vpn-bot/warp-split.disabled`), table 51820 holds only the
  anti-loop route via the WAN, AWG is uninstalled and every VLESS/SOCKS5 packet leaves from the `out-warp`
  address (`WARP_PROXY_EGRESS=true`, xray `sendThrough 172.16.0.2`, danted `external: 172.16.0.2`) via
  `eth0` with its own MASQUERADE — a healthy state the check called an outage. Intent is now read from the
  same places the bot uses, read-only: `warp_settings.enabled` (`vpn.db`, `sqlite3` `mode=ro`), the split
  marker, the split list (non-empty → selective; empty/absent → full tunnel, the state in which
  `vpn-bot-warp-split apply` refuses to blackhole and leaves awg-quick's default), `/etc/vpn-bot/uninstalled/awg`,
  the live xray `config.json` and `/etc/danted.conf`; the facts from `awg show … fwmark`, `ip -4 route show
  table T`, `n_table` of `vpn-bot-warp-split-state status`, `ip -4 rule show`, `ip -4 -br addr show`, `ip -4
  route show default`, `ip -4 route get <probe> from <A>` (a FIB lookup — no packet; the probe is a TEST-NET
  address outside the list) and `iptables -t nat -S POSTROUTING`. **`warp`**: not deployed / turned off by the
  administrator → 🟢 (with a note when `out-warp` is up all the same); turned on without a fwmark → 🔴; split
  off → 🟢 with no route via `out-warp` in T, 🟡 with any, 🟡 with a default (the PR #274 class: «off» became a
  full tunnel); selective → 🟢 when the `dev out-warp` prefixes equal the list, 🟡 otherwise or with a default;
  full tunnel → 🔴 without its default. **`warp:rule`** (`from <AWG_NETWORK> lookup T`) only while AWG is
  installed (🟡 instead of 🔴 with split off). **`warp:clients_nat`**, only while AWG is installed and split is not
  off: a MASQUERADE/SNAT on `out-warp` for the client subnet, else 🔴 «AWG clients leave into WARP without SNAT»;
  without AWG clients it is not shown (recipe drift is the host invariants' business). **`warp:egress`**, per address A a proxy sends from (an address
  on another interface is skipped), whatever `warp_settings` says: A not on an up `out-warp` → 🔴 in every
  mode; split off → the probe via the WAN (from the default route, not «eth0») plus a MASQUERADE/SNAT covering
  A on it, else 🔴 «VLESS/SOCKS5 leave with A and no SNAT; hy2 may still work»; selective → the first listed
  prefix via `out-warp` and a probe outside the list as with split off; full tunnel → via `out-warp`. Through
  `out-warp` the tunnel address needs no NAT (its source is the one WARP accepts; `vpn-bot-warp-routes` installs
  none for source-bind proxies), another address on `out-warp` needs `-o out-warp` MASQUERADE/SNAT; through the
  WAN A always needs SNAT. `WARP_PROXY_EGRESS` on with nobody bound to the tunnel address
  → 🟡; unreadable addresses / WAN / nat table → 🟡, never a guessed 🔴. **Items in the reader's language**: an item may carry `msg` + `args` next to the English `text`; the bot
  renders `wizard_item_<msg>` (new keys in `i18n/ru.py` / `i18n/en.py`) and falls back to `text` for a message
  it does not know or arguments that do not fill it (`services/wizard.py`, `bot/wizard_views.py`); the `warp`
  items use it. The helper also passes `mypy --strict` now (two pre-existing findings fixed). Tests
  (`tests/test_wizard_helpers.py`): every row of the matrix with stubs, the production host itself (all green,
  for `enabled` 0 and 1 and both flag spellings), the MASQUERADE for A removed → 🔴, no `-o out-warp`
  MASQUERADE (proxies on the tunnel address 🟢 and no client item without AWG; with AWG 🔴 only in
  `warp:clients_nat`; another address on `out-warp` 🔴), A removed from `out-warp`
  with the marker → 🔴, a non-`eth0` WAN, a read-only assertion over every `ip`/`iptables`/`awg` call, the
  helper's English templates equal to `i18n/en.py`, `snat_covers` and the tunnel-address parser against
  `warp/proxy_egress.py`; `tests/test_wizard_views.py` / `tests/test_wizard_service.py` for the rendering and
  the parsing. Docs: docs/wizard.md, docs/wizard.ru.md («The `warp` items: intent against fact»).

- **Relay pairing reads the bot's commit from a `git worktree` too; deploy Phase 1 no longer fails on
  `test_installer_source_of_this_repository`.** `services/relay_agents.py::installer_source` read
  `<root>/.git/HEAD` as if `.git` were always a directory. In a linked worktree — `deploy.sh` Phase 1 runs
  pytest in `git worktree add --detach "$WT" origin/main` — `.git` is a FILE `gitdir: <repo>/.git/worktrees/<name>`:
  the read failed, the commit was "unknown" (`relay_pair_no_commit`) and Phase 1 stopped at 1 failed / 4981
  passed while CI was green (the same host-leak class as #239/#241/#242). The checkout is still read from its
  files, no `git` subprocess: `.git` a directory → it is both the gitdir and the common dir (a plain checkout
  is read exactly as before); `.git` a regular file (not a symlink, ≤ 4 KiB, one line `gitdir: <path>`, a
  relative path from the checkout root) → that existing directory is the gitdir and its `commondir` file
  (relative to it; absent → the gitdir itself, as with `--separate-git-dir`) names the common dir. HEAD comes
  from the gitdir; a `ref:` (validated as before) from the gitdir, then the common dir, then the common
  `packed-refs`; `remote "origin"` from the common `config`. Anything else is `relay_pair_no_commit`. Tests: a
  synthetic worktree (detached HEAD; a branch from the common `packed-refs`, a loose common ref, a
  per-worktree ref first; a relative gitdir), `--separate-git-dir`, and refusals (no `gitdir:` prefix, two
  lines, oversized, not UTF-8, a missing or non-directory gitdir/commondir, a symlinked `.git` or `commondir`,
  a FIFO, no `.git`). **CI `tests-host-like` now runs pytest from `git worktree add --detach "$WT" HEAD`**
  (`test -f "$WT/.git"` asserts it really is a worktree), as Phase 1 does, so the next `.git` read that does
  not understand a worktree fails before merge; `tests/test_deploy_host_invariants.py` pins that step and
  Phase 1's worktree + pytest lines. `deploy.sh` is unchanged.
- **A host without Xray/AmneziaWG no longer starts with CRITICAL.** The startup drift reconcile
  reported a backend that was never installed (no `config.json`/`awg0.conf` and no keys of that
  type in any status) as degraded: a CRITICAL line and audit rows on every start of a
  protocol-less bot. That case is now skipped with an INFO line; any key, or the config, keeps
  the full reconcile.
- **A restart with nothing to change no longer writes `vpn.db`.** Three writes on every start or
  stop: the `warp_split_sources` seed used `INSERT OR IGNORE` on an AUTOINCREMENT table (each
  ignored insert advanced `sqlite_sequence`), `reset_runtime()` rewrote `updated_at` with every
  runtime column already zero, and `WarpManager.stop()` stamped `last_check_ts` although WARP
  never ran. All three now write only when there is something to change.

- **Host check: a false LATENT on ssh.socket's generator drop-in (docs/host-state.md#generator-output).**
  After #330 both hosts reported «foreign drop-in /run/systemd/generator/ssh.socket.d/addresses.conf
  is merged into ssh.socket». That file is not foreign: openssh-server's `sshd-socket-generator`
  writes it at every `daemon-reload` from the `Port` lines of the repo's own
  `00-vpn-bot-port.conf`. `vpn-bot-host-check` now judges a drop-in under
  `/run/systemd/generator{,.early,.late}/` as generator output: the generator it names
  (`# Automatically generated by <name>`, looked up in systemd's generator directories) must be a
  package's file (`dpkg -S`), unmodified (md5 from `dpkg-query --control-show <pkg> md5sums`); it is
  run the way systemd runs it — `<generator> <dir> <dir-early> <dir-late>`, measured on noble
  (openssh-server 1:9.6p1-3ubuntu13.20, systemd 255: one argument is required, only the first is
  written) — into a private `mktemp -d` under `$TMPDIR`, removed on exit, and its output is compared
  with the file. Byte-identical: **INFO** «generated by <generator> (<pkg>, unmodified) from <source>»;
  different, or no longer written: **MISMATCH** «stale generator output — daemon-reload needed»; the
  generator missing, masked, failing or timing out: **WARN**; no header, no package's, modified, no
  md5: **LATENT** as before. The "remove the winner and it flips" reading is not applied to
  generator output (it is rewritten at every `daemon-reload`). New row `ssh-port generator`: the
  ports of the generator's `ListenStream=` for ssh.socket must be the SSH ports (`SSH_PORT`, plus the
  old ones while a migration is in phase 1) — **OK**, else **LATENT** (only `override.conf` keeps
  ssh.socket on them); not compared while a migration is about to start (INFO), **PENDING** in
  Phase 1 while the deploy changes a file under `/etc/ssh`. An INFO never alerts: the LATENT already
  in `last.json` turns INFO at the next run and is dropped from what the bot reported, without a
  message. Tests substitute the generator, `dpkg-query` and `systemctl` on the #325 fixture.
- **`/warp_split_add` and `/warp_split_del` were undone by the next merge.** They wrote the list
  file directly, while the list is rebuilt from the database (origin `manual` + feeds): a prefix
  added by the command disappeared, a deleted one came back. They now go through the feed service
  like the panel's buttons; `del` leaves a feed-supplied prefix in place and says so.
  `/warp_split_reload` reported a reload without running the helper on an unchanged file — it now
  forces it, like «🔄 Применить».
- **Moderators.** `/start` from a moderator filed an access request that could be neither approved
  nor rejected; it now shows the main menu, which has a «🛡 Панель модератора» entry, and an old
  request of that kind closes without a role change. «Назад» from the requests/users lists and the
  result of a decision led to the superadmin panel and answered «Недостаточно прав» — they now open
  the panel of the actor's role.
- **«Назад» on the XHTTP profile step of «Выдать ключ»** hit the stale-callback alert.
- **«🔄 Перезапустить» on switched-off WARP routes switched them on.** The button is offered only
  while the routes are on, and the restart is refused otherwise.
- **No key on a switched-off module.** `XrayService.create_xray_key` and `AwgService.create_awg_key`
  check the module toggle (as Hysteria2 already did), and the admin wizard checks it at the
  protocol step and builds its menu from the same availability as the user wizard.
- **The user card offered actions the service refused** («Одобрить»/«Заблокировать» on a
  superadmin, «Заблокировать» to a moderator on a moderator, blocking oneself).
- **«Модули протоколов» showed «✅ Выключить» for a protocol switched off in `.env`.** It now shows
  «⛔ … · ℹ️ .env» with the flag name; the proxy screen marks a proxy whose module is off.
- «Отмена» and `/cancel` of a wizard started from a user card return to that card; the request
  detail has «📋 К заявкам»; manual MTU/expiry input has a «Отмена» button; «Заменить конфиг»
  returns to the WARP settings; an announcement cancels the same way at every step and marks
  protocols that are switched off; a pending owner of a Hysteria2 key is no longer told it is an
  Xray key.

- **The SOCKS5 and Hysteria2 buttons in Protocol modules did nothing.** Every handler matched
  `admin:module:…:[a-z]+`, which no name with a digit (`socks5`, `hysteria2`) satisfies, so
  «Disable»/«Enable» for those two never reached a handler. The patterns are `[a-z0-9]+` now,
  pinned by a test that routes every module callback to exactly one handler.
- **The Protocol modules texts promised what was no longer the whole story.** The panel and the
  first disable confirmation now explain both choices — what «Disable only» leaves on the server
  and what «Disable and remove from the server» removes — and say plainly that SOCKS5/MTProto
  accesses are marked deleted (the rows stay) while keys are deleted.
- **`.env.example` no longer switches the system bundle off.** It carried an uncommented
  `OFFSITE_BACKUP_SYSTEM_PATHS=` under "leave empty to use the built-in set", but an explicitly
  empty value empties the set — and with no paths the system bundle is not sent at all. A `.env`
  copied from the template sent no system bundle (or, with `_EXTRA_PATHS` set, only those
  paths). The line is commented out now, and the comment says what an empty value does; check an
  existing `.env` for an uncommented `OFFSITE_BACKUP_SYSTEM_PATHS=`.
- **A rollback could fire after a successful deploy.** `disarm()` is a function, and bash gives a
  function's caller back the ERR trap it had on entry when the function leaves it unset, so
  neither the main path nor `relay_phase2` ever cleared the rollback trap: any failing command
  after `DEPLOY OK` would have rolled a healthy host back. Both call sites now clear it in their
  own frame, and the EXIT handler always returns 0.

- **`Subscription-Userinfo` reports all-time traffic, so a client's counter cannot go
  backwards (#294).** The header a client (happ, v2rayTun) receives counted traffic under
  the «по текущим ключам» scope — a deliberate choice, on the grounds that it is the figure
  a user can verify from the keys they still hold. Inside a client app that answers the
  wrong question: the number reads as "what this account has used", and deleting a key made
  it go **down**. Deletion archives the key's bytes into `deleted_key_traffic_archive`,
  which the current-keys scope does not count, so the app said 900 on one refresh and 400
  on the next while the cabinet's all-time line still said 900 — a counter that moves
  backwards reads as data loss, not as a narrower scope. The header now uses the same
  all-time scope, from the same query, that the personal cabinet and the admin user card
  print on their second line; one line at the single point where the number is produced, so
  no summing logic is copied and the archive-vs-deleted-row double-count guard stays inside
  the scope. Unchanged on purpose: the cabinet and admin panel still show both scopes
  separately, `total=` is still never emitted, a measured zero is still reported while an
  absence is not, and no migration is involved.

- **Protocol modules panel: the disable texts now match what disabling does.** The panel
  title and the first disable confirmation said server-side accounts are not removed and
  must be cleaned up by hand. That has not been true since disable started calling the
  per-protocol purgers: each client's access is revoked on the backend (Xray client, AWG
  peer, Dante user, MTProto secret), Xray/AWG/Hysteria2 keys are deleted from the DB with
  their traffic archived, and SOCKS5/MTProto accesses are soft-deleted (no longer called a
  hard delete). Services, interfaces, firewall/ports and shared server configs/certificates
  are still left alone, and the texts now say so. The MTProto secret is revoked only in
  managed mode: in static mode the record is soft-deleted but the shared `MTPROTO_SECRET`
  keeps working, so both texts say to rotate it and restart the proxy. The final confirmation
  no longer says all data is "permanently destroyed": it says keys are deleted, SOCKS5/MTProto
  accesses are marked as deleted, and neither can be restored by re-enabling the protocol.
  `ProtocolModulesService.disable_protocol`
  returns `(deleted, failed)` instead of `deleted`, and when `failed > 0` the result message
  carries a warning (`module_disabled_partial`): those records stay in the DB, usually in
  `DELETE_FAILED` (`REVOKE_FAILED` for MTProto), access may persist, see `bot.log`. The
  order of operations and the purgers themselves are unchanged.

### Security

- **Secrets are redacted before any output is truncated.** `ShellRunner` used to keep only the
  first `max_output_chars` bytes of a child's stdout/stderr and redact `sensitive_values`
  afterwards, so a secret that crossed the limit was no longer matched and its prefix reached
  `result.stderr` and the WARNING log. It now captures each stream whole (up to a memory
  ceiling of 8 MiB, or 4 bytes per requested character), decodes, redacts the complete text
  (longest value first), and only then cuts it to the limit; a stream cut by the ceiling drops
  its incomplete UTF-8 tail and then, once, the longest tail that is the start of a sensitive
  value — the one fragment a single cut can leave. That check reads only the last
  `max(len(value)) - 1` characters, so a full 8 MiB capture costs milliseconds and output that
  merely repeats a secret's first character is not eaten away. stdout is now
  redacted too — no caller lists a value it needs back from stdout. Affected: the SOCKS5
  password (`chpasswd`, `set-password` helper), the AWG private key (`wg pubkey`) and preshared
  key (`wg set … preshared-key`). Two other places cut untrusted error text and now redact it
  first: `FeedFetchError` (a custom feed URL can carry credentials; the message is cut to
  512/200/160 characters for the source row, journal, alert and panel) and the anomaly
  auto-revoke failure quoted in admin alerts (cut to 120).
- **Four runtime dependencies bumped to clear 49 new `pip-audit` advisories.** Advisories
  published after the last green `main` run turned the `Dependency Audit` job red on the
  pinned set — and with it every PR, since both test jobs wait on that job:
  - `pillow` 12.3.0 → 13.0.0 (39 advisories). Held at the newest release, as
    `requirements.txt` says it must be: it decodes untrusted formats in C even though this
    bot only ever *writes* the config-QR PNGs. A major bump, so the QR path was checked
    under it: the round-trip tests decode the rendered PNGs and pass, with
    `DeprecationWarning` turned into an error.
  - `aiohttp` 3.14.3 → 3.14.5 (8 advisories, fixed from 3.14.4), the newest patch of the
    same 3.14 line. It pulls `yarl` 1.24.5 → 1.25.1.
  - `multidict` 6.7.1 → 6.9.1 (1 advisory), transitive via `aiohttp`/`yarl`; deliberately
    kept below 7.0 rather than taking the new major line.
  - `certifi` 2026.7.22 → 2026.10.23 (1 advisory, fixed from 2026.10.18), the CA bundle
    behind `aiogram`'s HTTPS.

  Nothing else moved: both hashed sets were regenerated with `pip-compile` upgrading only
  these packages, `constraints.txt` was re-synced from them, and no code changed.

## [3.0.0](https://github.com/Egor051/vpnbot/releases/tag/v3.0.0) — 2026-08-12

### Added

- **Hysteria2: a per-client bandwidth ceiling in the tracked server config.** `deploy/hysteria/config.yaml`
  now declares `bandwidth: {up: 95 mbps, down: 95 mbps}`. Hysteria2's Brutal congestion controller only
  engages when a bandwidth value is in play, and it does not measure the path — it sends at the rate it was
  told and holds that rate through loss — so a client that declares its own inflated figure (the field is
  exposed by v2rayN / NekoBox / Happ) would otherwise make this 1-vCPU box try to sustain it at every other
  client's expense. Server-side values are a limit **per client**, not a total shaper for the host, and the
  effective rate is `min(client value, server value)`; an omitted block is not a conservative default but no
  ceiling at all, which is why this belongs in the tracked template rather than in a hand edit on the host —
  the next `install-config.sh` run would drop it, exactly as `ignoreClientBandwidth` was lost when Hysteria2
  moved to UDP/443. `ignoreClientBandwidth` is deliberately **not** added: it is the mutually exclusive
  alternative (discard the client's request, force the non-Brutal controller). Takes effect only on the next
  `systemctl restart hysteria-server`. A regression test parses the tracked template and pins both values;
  `docs/hysteria.md` / `docs/hysteria.ru.md` document how a client opts into Brutal with its **own** real
  line speed, and why overstating it backfires.

- **All-in-one subscription — bot UI (`SUBSCRIPTION_ENABLED`, still `false` by
  default).** The last PR of the subscription series and the first one users can see —
  but only once the flag is on. With it off the bot behaves exactly as before: «Create
  key» does not offer the option, «My keys» renders no bundle group, and every
  `bundle:*` callback is refused by a guard rather than merely hidden, so a replayed or
  hand-typed payload cannot reach a service. No new button was added to the main menu.
  - **Create.** «All-in-One» joins the existing protocol list and reuses the same
    create wizard (note → fingerprint → expiry → confirm) rather than introducing a
    second flow. The **fingerprint is asked once and applied to all four VLESS
    children**, from the same keyboard a single VLESS key uses; the step is skipped
    when Xray is off, because then the bundle has no VLESS child to apply it to, and
    skipping the choice still falls back to the global `XRAY_FINGERPRINT` as before.
    The result screen always spells out what the bundle actually contains, names the
    protocols that were left out because their backend is switched off — a partial
    bundle is never presented as a complete one — and **ends with the subscription URL
    itself**, exactly as the single-key flow ends with the key's link, instead of
    parking the deliverable one tap away behind «Config». A backend that is on but
    degraded aborts the creation, which surfaces as a plain localized "try again later"
    instead of the operator-facing backend text.
  - **My keys.** An «All-in-One» group renders next to VLESS / AmneziaWG / Hysteria2
    (first page, up to five bundles, with the count stated when there are more). Every
    card carries the same five actions as a key card — Config · Stats · Revoke · Note ·
    Delete. A bundle's **child keys are not listed individually**: they are managed
    through their parent, and at five per page they filled the whole first page and
    pushed the bundle card (first page only) out of sight — plus each one offered a
    Revoke button that would silently break the subscription. The filter asks whether a
    bundle owns the row rather than testing `bundle_id IS NULL`, so a child whose apply
    died before it was attached stays visible instead of disappearing from every
    screen. The **AmneziaWG-is-a-separate-key** line lives on the bundle's own screens
    (detail, config, create, created) and no longer trails the key list, where an
    AmneziaWG group may well be sitting a few lines above it.
  - **Config** shows the subscription URL built from settings — the shared Hysteria2
    domain (`HYSTERIA2_SNI`, falling back to `HYSTERIA2_HOST`) and
    `SUBSCRIPTION_PUBLIC_PORT` — never a hardcoded host, and says plainly that the
    endpoint is not published when there is no public port. **No QR code:** the
    dependency tree has no QR library and this feature is not a reason to add one, so
    the URL is emitted as a tap-to-copy `<code>` block. The token is written to the
    chat and nowhere else — no log line formats it.
  - **Stats** are summed over the bundle **and split per protocol** (VLESS vs.
    Hysteria2). The two numbers come from different sources — Xray's stats API and the
    Hysteria2 trafficStats endpoint — so one can be unavailable while the other is
    fine; a single figure would hide both that and where a traffic spike came from.
  - **Revoke / Delete** ask for confirmation and then call `KeyBundleService`
    (cascade to the children plus token rotation on revoke); **Note** reuses the
    per-key note wizard.
  - New `KeyBundleViewService` carries the read side and the note, leaving
    `KeyBundleService` (lifecycle) untouched; both refuse every call while the flag is
    off. Going live still needs the manual steps in `docs/subscription.md` — flipping
    the flag in the live `.env`, installing the unit, and the TLS/port/ufw setup.

- **All-in-one subscription HTTP endpoint — a separate process (`SUBSCRIPTION_ENABLED`,
  still `false` by default).** `python -m subscription_server` (unit
  `deploy/vpn-bot-subscription.service`) serves exactly one route, `GET /sub/{token}`,
  returning the base64 subscription body of a bundle: each active child rendered by
  **the same link builders the single-key view uses** (`XrayService._build_vless_link`,
  `bot.formatters.format_hysteria2_link`), so a sub-URL link can never drift from the
  link the bot hands out — pinned by a test that compares the two. Built to the
  `hy2_auth` pattern: it opens `vpn.db` **read-only** (`mode=ro`, reads go through the
  ordinary repositories) and re-reads it live on every request, so a revoke, a token
  rotation or a delete applies on the very next fetch, without a restart and while the
  bot is down; it also reopens the connection if the database file is swapped
  underneath it (restore by rename). Fail-closed throughout: unknown token, revoked or
  deleted bundle, a bundle left with no active children, a malformed child row, an
  unreadable DB and the feature flag being off all return **the same empty 404**, so
  the endpoint cannot confirm that a token exists and never emits a partial config or
  a 5xx traceback. Response headers: `Profile-Title` (the bundle's label),
  `Profile-Update-Interval`, `Subscription-Userinfo` (`upload`/`download` only when
  traffic was actually measured, `expire` from the children's shared `expires_at`;
  `total` is never invented) and `Cache-Control: no-store`. Per-client rate limiting
  (`SUBSCRIPTION_RATE_LIMIT_SECONDS`) is applied before the DB is touched. The token
  never reaches a log: the runner disables aiohttp's access log, the app installs a
  redacting filter on it, `aiosqlite`'s parameter-printing DEBUG log is pinned to
  INFO, and every log line identifies a request by a SHA-256 fingerprint instead.
  **TLS is terminated by the process itself** (aiohttp `ssl_context`) on
  `SUBSCRIPTION_PUBLIC_PORT` — no reverse proxy is introduced — reading a
  group-readable copy of the existing Let's Encrypt material as the unprivileged
  `vpn-bot` user; a public port without TLS material makes the process refuse to
  start, and the plain-HTTP bind is validated to be loopback (default `127.0.0.1:8445`,
  deliberately not `8443`, which is already used by `XRAY_XHTTP_PORT` and
  `MTPROTO_PORT`). The unit is reported as **drift** and installed by hand like every
  other non-bot unit (`deploy.sh` auto-installs only `vpn-bot.service`); Phase 1 gains
  an informational, never-fatal check that the unit is loaded and the configured ports
  are listening, and the firewall rule ships as the tracked, re-runnable
  `deploy/ufw-subscription.sh` instead of a hand-typed `ufw allow`. Runbook:
  `docs/subscription.md`. Still no bot UI — nothing changes for users yet.

- **All-in-one subscription bundles — service layer (`SUBSCRIPTION_ENABLED`, default
  `false`).** A bundle is a parent `key_bundles` record owning one child VPN key per
  enabled protocol — VLESS (TCP), every VLESS (HTTP) profile and Hysteria2 — so a
  single subscription URL can later carry them all. Children are provisioned,
  revoked and deleted exclusively through the existing per-protocol service paths,
  so they keep the usual `xray_tcp_*` / `xray_http_*` / `hy2_*` labels and stay
  visible to reconciliation and anomaly detection; the bundle's own `bundle_*` label
  is display-only. Creation is atomic (a failure part-way unwinds the already-created
  children on both the backends and in the DB), all children share one `expires_at`,
  and deletion always removes children before the bundle row — the `ON DELETE
  RESTRICT` from the v32 schema makes the wrong order impossible. Partial-provisioning
  policy: a protocol switched **off** is skipped silently, a protocol that is **on but
  degraded** aborts the whole creation. There is no UI and no subscription endpoint
  yet, and the service refuses every operation while `SUBSCRIPTION_ENABLED` is `false`,
  so bot behaviour is unchanged.

- **XHTTP client transport profiles for VLESS (HTTP) keys.** Creating a VLESS (HTTP)
  key now has a third step — a client-side transport profile: **base** (universal,
  byte-for-byte the previous link), **multi** (multi-connection: `packet-up` with
  split-post + rotating xmux for throttling-resistant long sessions) and **antisib**
  (anti-blocking: single-channel xmux to survive TLS-handshake-count blocking). All three
  are clients on the same loopback XHTTP inbound (`mode: auto`), so nothing changes
  server-side — the profile only tunes `mode` / `xhttpSettings.extra` in the generated
  link and is immutable per key. `multi` needs Xray-core v25.3.6+ on the client
  (`hMaxReusableSecs`). Adds the `xhttp_profile` column (migration v28, backfilled to
  `base`) and rewrites existing Xray email labels into the transport/profile-aware
  scheme (`xray_tcp_<rnd>` / `xray_http_<profile>_<rnd>`; UUIDs are never touched).
  Documented in `docs/xray-xhttp-inbound.md`.
- **Hysteria2 documented in the in-bot FAQ ("Помощь").** The help section's
  protocol-related answers now cover Hysteria2 alongside AWG and Xray, so users
  who receive a Hysteria2 key get matching guidance. The *connect* tab recommends
  NekoBox/Hiddify and notes Hysteria2 is a link-only profile; the *choice* tab
  becomes a three-way AWG/Xray/Hysteria2 comparison (its button relabelled to
  "Какой протокол выбрать?" / "Which protocol to choose?"); *trouble* gains a
  Hysteria2/UDP block (client support, UDP throttling, no MTU/fingerprint knobs);
  and the *security* and *support* tabs list Hysteria2 too. No new FAQ topic was
  added — the existing tabs were adapted, with the `ru` and `en` locales updated
  in lockstep.
- **Hysteria2 operational parity: backend-health, diagnostics & recovery backup.**
  Closes the last non-Traffic-Stats-API gaps between Hysteria2 and Xray/AWG. (1) A
  new `adapters/hysteria_auth_health.py` probe polls the `hy2_auth` `GET /healthz`
  endpoint on a background loop (`HYSTERIA2_HEALTH_INTERVAL`, default 60 s) and
  reflects it as the **Hysteria2: OK/DEGRADED** entry in `BackendHealth` — the
  dashboard and health panel no longer report Hysteria2 permanently "OK" while its
  data plane is down. Because Hysteria2 issuance/revocation are pure `vpn.db` writes
  with no apply step, a degraded mark is informational only and never blocks
  mutations. (2) The admin **diagnostics** panel now runs `systemctl is-active` on
  the Hysteria2 units (`HYSTERIA2_AUTH_SERVICE_NAME`=`vpn-bot-hy2-auth`,
  `HYSTERIA2_SERVICE_NAME`=`hysteria-server`) when Hysteria2 is enabled. (3) The
  hysteria-server config (`HYSTERIA2_CONFIG_PATH`, default `/etc/hysteria/config.yaml`)
  is bundled into the offsite recovery archive, mirroring the Xray/AWG config backup.
  (4) `AnomalyDetectionService` is now wired to `BackendHealth`, so its
  skipped-revocation counter increments across all protocols. New settings:
  `HYSTERIA2_{HEALTH_INTERVAL,SERVICE_NAME,AUTH_SERVICE_NAME,CONFIG_PATH}`. Note:
  per-key traffic, the online count and revoke-kick remain gated on the Traffic
  Stats API (`HYSTERIA2_STATS_SECRET`) — that data is only obtainable from
  `hysteria-server` itself and cannot be synthesised by the bot.
- **Hysteria2 technical parity via the Traffic Stats API.** Hysteria2 keys now
  reach feature parity with Xray/AWG for observability and lifecycle. A new
  `adapters/hysteria_stats.py` (`HysteriaStatsAdapter`) reads the Hysteria2
  Traffic Stats API (`GET /traffic`, `GET /online`) over loopback and POSTs
  `/kick`, keyed by the same `hy2_<hex>` label the auth endpoint returns. This adds:
  per-key **traffic stats** (background `_hysteria_stats_loop` + on-demand views,
  non-destructive reads), the **online-clients** counter (Hy2 leg in the server
  status panel), **dashboard** per-protocol breakdown (active keys + traffic
  bytes), a **backend-health** entry, **anomaly detection** by concurrent-connection
  count (`ANOMALY_HYSTERIA2_MAX_CONN`, alert + optional auto-revoke), and
  **immediate session termination on revoke/delete/expiry/block** via a best-effort
  `/kick` (previously a live session survived until the client reconnected). New
  settings: `HYSTERIA2_STATS_{LISTEN,SECRET,INTERVAL}` and
  `ANOMALY_HYSTERIA2_MAX_CONN`. The whole surface stays inert unless
  `HYSTERIA2_STATS_SECRET` is set (which must equal `trafficStats.secret` in
  `/etc/hysteria/config.yaml`), so existing deployments are unaffected.
- **Hysteria2 (apernet v2) integration with `auth: type: http`.** The bot can now
  issue, revoke and delete Hysteria2 `vpn_key`s dynamically with **no data-plane
  restarts**. Authentication is handled by a new standalone process,
  `python -m hy2_auth`: Hysteria POSTs each handshake to a loopback endpoint that
  live-reads `vpn.db` read-only and validates the per-key token in constant time
  (`hmac.compare_digest`), returning `{"ok": …, "id": <label>}` and always HTTP 200.
  The endpoint is fully decoupled from the bot (it never imports `bot`/`aiogram`,
  binds loopback only, and keeps working while the bot is down). Per-key secrets
  (`secrets.token_hex(24)`) live only in `payload_json`; the stats label is
  `hy2_<hex>`. New settings: `HYSTERIA2_{ENABLED,HOST,PORT,SNI,OBFS_PASSWORD,INSECURE,AUTH_LISTEN}`
  (`HYSTERIA2_OBFS_PASSWORD` must match the salamander password in
  `/etc/hysteria/config.yaml`). A new `hysteria2` protocol module gates issuance in
  the admin panel, and `deploy/vpn-bot-hy2-auth.service` is provided for the operator.
  Includes a table-rebuild migration (schema v29) that widens the `vpn_keys.key_type`
  CHECK to allow `'hysteria2'` (idempotent; UUIDs of existing keys preserved).
- **Slash-command menu in Telegram (`set_my_commands`).** On startup the bot now
  publishes its commands so they appear in Telegram's command menu (the «/» button)
  with localized descriptions. Regular users see the public commands (`/start`,
  `/menu`, `/settings`, `/help`, `/faq`, `/cancel`); superadmins additionally see
  the privileged ones (`/admin`, `/moderator`, `/warp_split_*`) scoped to their own
  chat (`BotCommandScopeChat`) so they never leak into the public menu. Descriptions
  are served in ru/en plus the configured `BOT_LANGUAGE` fallback. A failed sync is
  logged and never blocks startup — commands still work by typing them.
- **WARP kill-switch (fail-closed) and config-installed state (schema v30).** The
  ⚙️ Settings sub-panel of the WARP («Outbound IP masking») panel gains a **🛡 kill-switch**
  toggle, persisted in `warp_settings.kill_switch` (migration v30, default off). When on **and**
  the health monitor runs in legacy (non-observer) mode, a tunnel-down now *keeps* the routes in
  place so masked traffic blackholes on the dead interface instead of falling back to the direct
  path and leaking the real server IP. It is a bot-side control and only enforces in legacy mode;
  in observer mode the routes are systemd-owned, so fail-closed there is `warp-failsafe`'s job.
  The same migration adds `warp_settings.config_installed`, decoupling "a config is installed"
  from `routes_count > 0` so a full-tunnel `AllowedIPs = 0.0.0.0/0` (whose routes the helper
  strips) no longer makes the module refuse to start; installs that already produced routes are
  backfilled to installed. Documented in `docs/warp.md` (Kill-switch).

### Changed

- **Key and subscription screens brought to one standard.** Every manageable entity — a
  single key and an all-in-one subscription alike — now offers the same actions in the
  same order: **Конфиг · Редактировать заметку · Fingerprint (where it applies) · Отозвать
  · Удалить**. The «Статистика» button is gone from both: the traffic it used to hide is
  printed on the screen itself, sampled live on open with a short per-viewer cooldown that
  falls back to the cached counters instead of refusing to open the screen. An admin
  reading another user's traffic is still recorded in the audit trail; an owner reading
  their own counters no longer writes a row per navigation tap.
  - «Мои ключи» shows **three entries per page** (the cards grew a traffic block) and puts
    each entry's status **behind a dot in its heading**, matching its own button, instead
    of spending a line on it.
  - The create menu is ordered **VLESS · Hysteria2 · AmneziaWG 2.0 · All-in-One**.

- **All-in-one subscription: ordering, preference marks and a fingerprint you can change.**
  - The subscription is served **best-connection-first** — VLESS (TCP), Hysteria2, then the
    VLESS (HTTP) profiles from fastest to slowest — and every entry's display name carries a
    **preference mark** (`🟢` / `🟡` / `🟠` / `🔴`) after an underscore, so the profile list a
    client imports reads as the order to try them in. The mark rides the link's `#fragment`
    only: stored labels, standalone-key links, stats and reconciliation are untouched. The
    order comes from the composition seam rather than child `id`, so subscriptions created
    earlier are served in the current order too, and «Состав» lists the same sequence.
  - The bundle screens explain the colours above the AmneziaWG notice, whose first word is
    now «набор».
  - **The fingerprint of an existing subscription can be changed**, through the same wizard
    and the same per-key service call a standalone key uses; it re-stamps every active VLESS
    child at once. The row is absent when the bundle holds no VLESS child.
  - Choosing «All-in-One» now shows the AmneziaWG notice **before** the wizard starts,
    behind a single «✅ Понятно» button, rather than at the end.

- **XHTTP transport profiles reordered and reworded.** «Мультиподключение» is offered before
  «Антисибирский» everywhere (creation menus, admin issue flow, subscription composition,
  docs). The base profile's button icon is now 📄, and the multi/anti-blocking descriptions
  shown above the preset menu were rewritten to say what each one is actually for.

- **Per-test wall-clock ceilings (`pytest-timeout`), so a hung test fails instead of
  stalling the deploy.** Insurance, not a fix — a test that trips a ceiling is
  reporting a hang, and the hang is still the bug to go and fix. It exists because
  `deploy.sh` runs this suite as a Phase 1 gate on the production host, where one
  wedged test does not fail the gate, it holds it open indefinitely and blocks the
  deploy it was supposed to protect. A bounded `FAILED` with a traceback is
  diagnosable; an open-ended hang is not. The default is 120s (~4x the slowest
  legitimate test) with `timeout_method = "signal"`, so only the offending test dies
  and the run continues; the suites that shell out to `deploy.sh` set a much tighter
  60s of their own, since a healthy run there is milliseconds. `pytest-timeout`
  neither reorders nor parallelises collection, so Phase 1 still reproduces CI 1:1.

- **VLESS transport buttons now spell out which transport is which.** On the
  "Choose VLESS transport" step, the two buttons carry an extra parenthetical —
  `VLESS (TCP) (базовый)` / `VLESS (TCP) (basic)` and
  `VLESS (HTTP) (альтернативный)` / `VLESS (HTTP) (alternative)` — so users pick
  the base transport by default and reach for HTTP only as the alternative. The
  new labels are localised (`btn_vless_tcp` / `btn_vless_http`) and apply to both
  the self-service and admin key-issuing flows; the underlying callbacks, key
  display names and transport identity are unchanged.
- **Dev-gate docs realigned with CI.** `README.md`, `README_RU.md` and
  `CONTRIBUTING.md` now show the exact gates CI (`.github/workflows/ci.yml`) and the
  `Makefile` run: `mypy --strict` also covers `db/ hy2_auth/ warp/`, and the pytest
  coverage floor is `--cov-fail-under=62` (both were previously documented as the
  shorter mypy set and 60%). Also documented the previously undocumented XHTTP
  client transport profiles and corrected the privilege-separation plan's sudoers
  entrypoint list to include the optional WARP helpers.
- **BREAKING: `vpnbot-*` → `vpn-bot-*` naming unified.** The privileged helpers,
  systemd units, sudoers file/aliases and the `/etc/vpnbot` + `/etc/mtproxy/vpnbot`
  config directories were renamed from the inconsistent `vpnbot` token to the
  hyphenated `vpn-bot` that already names the service, user and `/run/vpn-bot`.
  Helpers are now `/usr/local/sbin/vpn-bot-*`; the sudoers file installs to
  `/etc/sudoers.d/vpn-bot` with `VPN_BOT_*` aliases; units are
  `vpn-bot-hy2-auth.service` / `vpn-bot-warp-split.service`; config lives under
  `/etc/vpn-bot` and `/etc/mtproxy/vpn-bot`. `deploy/setup-nonroot-helper-mode.sh`
  migrates existing installs (moves the config dirs; removes the stale
  helpers/sudoers/unit/drop-in). The offsite backup filename prefixes
  (`vpnbot_backup_`/`vpnbot_recovery_`) and the GitHub repository name are
  intentionally unchanged.
- **deploy/ & scripts/ security-review hardening.** Closed a TOCTOU in the WARP
  config-install helper that could smuggle an `awg-quick` `PostUp` hook onto disk
  (root code-exec) by validating on a single `O_NOFOLLOW` read; run the MTProxy
  managed wrapper as root so it can read the root-owned managed files and drop the
  proxy via `-u`; gated security-critical env overrides behind sudo in the WARP
  split helpers; pinned the split-apply sudoers grant to zero arguments; made the
  WARP WAN device and endpoint dynamic (no hardcoded `eth0`/Cloudflare IP); and
  corrected docs that mislabelled the root+api unit as the non-root production unit.
- **Server status detailed block reordered, and its state resets on toggle-off.**
  In the "статус сервера" panel's detailed-metrics block the **uptime** («Аптайм»)
  now comes first and the **load average** («Средняя нагрузка») second (previously
  the reverse). Turning the detailed-metrics toggle off now fully resets the
  detailed state: alongside clearing the accumulated network history, the detailed
  fields are stripped off the cached samples so the block collapses to "no data"
  on the very next render instead of lingering on the last detailed reading until
  the sampler produces a fresh base one.
- **Documentation restructured into a short README plus topical `docs/`.** `README.md`
  and `README_RU.md` are now concise overviews (~260 lines each, down from ~1400) with a
  Quick Start, an architecture diagram, a key-variable table, and a documentation index.
  The deep content moved into bilingual (`*.md` + `*.ru.md`) guides under `docs/`:
  `configuration.md` (full env-var reference), `deployment.md`, `operations.md`,
  `proxy.md`, and `warp.md`. The repeated api/root warning is now stated once
  (`docs/deployment.md`), the env reference is no longer duplicated across README and
  `.env.example`, internal "Package N" labels were removed from the docs, and the
  documentation-drift guard tests now check the new canonical doc locations. Add
  screenshots to `docs/images/` (see that folder's README).
- **WARP auto-switch is now time-based with an adaptive ping cadence.** The health
  monitor no longer counts consecutive probes; it switches **warp → direct** only after
  60 s of *continuous* no-response and **direct → warp** only after 60 s of *continuous*
  success (a single opposite probe resets the running window). The probe interval is
  adaptive: 10 s during normal operation, speeding up to 3 s the moment a probe gets no
  response so an outage — and the start of recovery — is detected quickly. The windows
  and both intervals are tunable via `WARP_MONITOR_FAIL_WINDOW_SECONDS`,
  `WARP_MONITOR_RECOVER_WINDOW_SECONDS`, `WARP_MONITOR_INTERVAL_SECONDS` and
  `WARP_MONITOR_FAST_INTERVAL_SECONDS`. **Breaking:** the old count-based
  `WARP_MONITOR_FAIL_THRESHOLD` / `WARP_MONITOR_SUCCESS_THRESHOLD` env vars are removed.

### Fixed

- **The Python services ran with a 1024 open-file ceiling.** Neither `vpn-bot.service` nor
  `vpn-bot-subscription.service` set `LimitNOFILE`, so both inherited systemd's default soft
  limit of 1024 (measured on the host 2026-08-11) while the backends beside them set theirs
  explicitly — xray 1000000, hysteria 524287. The subscription endpoint is the one that
  matters: it terminates TLS on the public port itself, so 1024 is a low ceiling for it.
  Every unit that starts the project interpreter now sets `LimitNOFILE=65536` — a literal
  rather than `infinity`, since the host hard limit is 524288 and none of these processes
  work with hundreds of thousands of descriptors. `deploy.sh` installs only
  `vpn-bot.service`; `vpn-bot-subscription.service` and `vpn-bot-hy2-auth.service` (running
  on the host as `vpnbot-hy2-auth`) are reported as drift and applied by hand.
  `tests/test_deploy_unit_nofile_limits.py` guards the floor by parsing the unit files in
  the repo — never the live host.

- **A foreign key's card offered different buttons depending on how you reached it.**
  Every key screen is rendered under an *owner context*: non-`None` means "an admin is
  looking at somebody else's key", and the keyboard then drops the owner-only actions
  (note, fingerprint) and sends «к списку» back to that user's key list. `bot/handlers/
  callbacks.py` re-renders the same card when a wizard is cancelled and did it *without*
  that context, so an admin who cancelled out of a wizard on a foreign key got the owner's
  keyboard on it. The rule now lives once, as `bot.handlers.common.admin_owner_context`,
  and both paths call it.

- **The subscription header was a third, independent traffic figure.** `Subscription-
  Userinfo` summed this bundle's ACTIVE children, and only those whose counters a poll had
  confirmed — so revoking a child silently dropped bytes it had already moved, a key
  outside the bundle never counted at all, and one account could read three different
  numbers: the cabinet's, the dashboard's, and whatever a VPN client showed. The header now
  comes off the same scoped query as everything else (`repositories.traffic_scope`) under
  the **«по текущим ключам»** scope — the one a user can verify from the keys they still
  have. A measured zero is reported as `upload=0; download=0`; an owner with no traffic
  rows at all still yields no counter rather than a fabricated zero, and `total=` is still
  never emitted. `subscription_server` is a separate process — `deploy.sh` restarts it as a
  sidecar (#282).

- **Cancelling the fingerprint wizard threw you out to the main menu.** The wizard shares
  one cancel handler with every other FSM flow, and that handler reads its destination from
  `cancel_target` in the FSM data. The two fingerprint entry points — a key's and a
  bundle's — were the only ones that never wrote it, so cancel fell through to the default
  `menu:main`. Both now store the card they were opened from, exactly as the note wizard
  already did, and «Отмена» returns to that card.

- **`/warp_split_list` failed outright once the feeds filled the list.** The command
  rendered every prefix into one message; Telegram caps a message at 4096 characters and
  269 prefixes render to 8115, so the call came back as `TelegramBadRequest("message is
  too long")` and the admin got an error instead of a list. The data was never at fault —
  the list file and the `warp_split_prefixes`/`warp_split_sources` tables agree byte for
  byte. Above a named threshold (`WARP_SPLIT_LIST_MESSAGE_LIMIT`, 3500 characters, with
  margin for the header and the per-line markup) the list is now delivered as
  `warp-split-list.txt` — plain text, one prefix per line, greppable and pasteable back
  into `/warp_split_add` — with the count in the caption. Shorter lists are unchanged.
  `/warp_split_add` and `/warp_split_del` print only the tokens they were given, never the
  whole list, so neither carries the same mine.

- **A key with no backend counter yet reported as "stats unavailable".** xray creates its
  per-user counters **lazily**, on a key's first packet: straight after an xray restart
  `xray api statsquery` lists none at all, and one real connection makes exactly the
  counters that connection touched appear. hysteria2's `/traffic` behaves the same way —
  it lists only ids that have moved data since the server started. The collector treated a
  missing counter as a backend failure and wrote `available = 0`. Absent counter and dead
  backend are now two outcomes: a failed query still marks the key unavailable, while an
  answer that simply has no counter for the label only moves `last_attempt_at` and leaves
  the accumulated totals, the raw counters and `available` untouched.

- **The same key showed different traffic on different screens.** Four renderers read
  `TrafficStats.available` and each drew its own conclusion — the key card printed the
  accumulated totals and marked them stale, the bundle card **hid** them and summed a `0`
  into the subscription total, the admin list and the user card had two more variants. So
  a subscription read «0 B» while the key listed one tap below it read the real figure.
  All four now go through one helper (`bot.formatters.traffic_figures`): the numbers always
  come from the accumulated totals, `available` decides only whether they carry a staleness
  mark, and a zero appears only when the total really is zero.

- **The personal cabinet and the dashboard answered different questions about the same
  account.** The cabinet summed `↓` over an owner's non-deleted keys; the dashboard summed
  `↓ + ↑` over every key plus the deleted-key archive. Neither was wrong and neither said
  what it was counting. There is now **one** parameterised query behind both
  (`repositories.traffic_scope`), and every screen names the scope it shows:
  - **«По текущим ключам»** — keys with `status != 'deleted'`, no archive.
  - **«За всё время»** — the above plus `deleted_key_traffic_archive`.
  - The personal cabinet and the admin user card show **both**, each split into `↓ / ↑ /
    сумма`. The dashboard's top-5 stays one sorted number per user (a split makes the row
    unreadable) and is now labelled «за всё время» in the heading.
  - The live branch of every all-time aggregate gained `AND k.status <> 'deleted'`. It does
    not fire today — deletion archives the totals and drops the stats row, so the two sets
    do not overlap — but nothing enforced that, and `TrafficScope` now refuses the
    double-counting combination at construction time.
  - `traffic_totals` (Итого / Xray / AWG / Hy2 / Среднее на ключ) keeps computing its sum
    and its average over **one** dataset, so the average stays the average of the total
    printed beside it.
  - The admin user card aggregated the same `limit=10` page it renders, so a user with an
    eleventh key silently under-reported. The aggregate now counts every key; the limit
    bounds the displayed list only.

- **A Hysteria2 trial request was impossible (schema v36).** The trial wizard has drawn a
  Hysteria2 button ever since the protocol shipped, and the approval path in
  `services/trial_access.py` has always known how to provision one — only the CHECK on
  `trial_key_requests.key_type`, written back in `_migrate_v13`, still listed
  `('xray','awg')`, so tapping the button died with `IntegrityError` on the INSERT that
  records the request. `_migrate_v36` rebuilds the table with `('xray','awg','hysteria2')`,
  carrying every row and both indexes across (including the partial unique index that
  guards against a double-granted trial). Nothing in the schema REFERENCES
  `trial_key_requests`, so the rebuild runs with foreign-key enforcement left **on**.
  The schema-equivalence guard now compares **CHECK constraints** too — no PRAGMA exposes
  them, and a widened enum that forgets its rebuild is otherwise invisible to every
  column, foreign-key and index check.

- **One household could not refresh its subscription, and the refusal was invisible.**
  The endpoint's rate limit is keyed by the **peer address** and allowed exactly one
  request per `SUBSCRIPTION_RATE_LIMIT_SECONDS` (default 5). Everything behind one home
  NAT is therefore a single client: two phones updating the subscription in the same
  second throttled each other, and a client that opens the sub-URL twice on launch — some
  do — threw away its own second request. Measured live on 2026-08-08: three requests
  inside the window answered `429/429/429`, one request per 20s answered `200`.
  - **Burst.** `bot.rate_limit.RateLimiter` is now a fixed-window counter taking an
    optional `burst` (default `1`), so it accepts `burst` calls per window instead of
    one. The default keeps every existing call site — all of them in the bot — behaving
    exactly as before: one call, then wait, with a refusal that never extends the window.
    The endpoint passes the new **`SUBSCRIPTION_RATE_LIMIT_BURST`** (default `5`,
    1–100), i.e. 5 requests per 5s per address out of the box.
  - **A refused request is now logged** at `WARNING` with the limiter bucket, the limit
    it hit and the `Retry-After` it was given, so a throttled client is diagnosable from
    `journalctl` — previously only the success path logged, and a `429` left no trace at
    all. The line carries **no token and no fingerprint of one**: the limit is still
    decided *before* the token is looked at, so neither the response nor the log can be
    used to tell a token that exists from one that does not.
  - `Retry-After` carries the remainder of the current window rather than a constant,
    and the counter admits the full burst again once the window ends.

- **A deploy restarted `vpn-bot` only, so half of it never shipped.** Two more units run the
  same checkout from their own systemd units and hold the code in memory — the subscription
  endpoint (`subscription_server/`) and the Hysteria2 auth endpoint (`hy2_auth/`) — and
  `scripts/deploy.sh` Phase 2 never touched them. Every PR under those packages, or under
  `services/key_bundles.py` or the shared link formatters, therefore went out **half-deployed**
  behind a fully green report. Observed live on 2026-08-08: PR #281 reached the bot at 13:56
  while the subscription endpoint kept serving the previous link order, without preference
  marks, until an unrelated host reboot at 15:20 restarted it by accident. Phase 2 now restarts
  each of these sidecars — after `vpn-bot` is confirmed active and after the shared-WAL DB
  ownership gate, since they open the same `vpn.db`. The unit names come from the variables that
  already carry them (`SUBSCRIPTION_UNIT`, and `HYSTERIA2_AUTH_SERVICE_NAME` from the live
  `.env`), never from a literal. The decision is made from the pre-deploy state snapshotted in
  Phase 1: only a unit that was **active** is restarted; an absent or inactive one is skipped and
  left as it was, so the hand-install (drift) policy for both units is unchanged — the deploy
  still installs, enables and starts nothing. A unit that was active and does not come back is
  the one fatal case and goes through the normal rollback; a port that does not answer while the
  unit itself is active stays informational. Both the `PHASE1_ONLY` report and the `DEPLOY OK`
  block now carry one line per unit (`restarted` / `skipped (was inactive)` /
  `skipped (absent)`), so a half-deployed host can no longer be invisible. Restarting the
  Hysteria2 auth endpoint rejects new handshakes for the few seconds it is down (the service is
  fail-closed by design), so mutating deploys still belong in a low-traffic window.

- **The deploy's helper-drift gate was blind to the WARP split helpers and reported
  green anyway.** `OUT_OF_REPO_HELPERS` in `scripts/deploy.sh` lists the helpers whose
  tracked `scripts/` source is kept in sync with the installed `/usr/local/sbin` copy;
  four installed helpers — `vpn-bot-warp-split`, `vpn-bot-warp-split-state`,
  `vpn-bot-warp-split-apply` and `warp-failsafe` — were never registered. Observed live
  on 2026-08-01: PR #274 changed `scripts/vpn-bot-warp-split`, the deploy succeeded and
  printed *"out-of-repo helpers already matched the checkout (no drift to close)"*, and
  `/usr/local/sbin/vpn-bot-warp-split` kept running the old code. A gate that cannot see
  a file but still reports on it is worse than no gate, because the report is what the
  operator trusts.
  - **Fix.** All four are registered (`absent-ok` — the split layer is installed
    unconditionally but never auto-enabled, so an absent copy means "not deployed here",
    not drift). Phase 2 now reinstalls a drifted copy like any other helper.
  - **They are refreshed on disk but deliberately never re-applied**, unlike
    `warp-routes` and `vpnbot-hy2-warp-mark`. The split ON/OFF state belongs to the
    operator via the root-owned `/etc/vpn-bot/warp-split.disabled` marker and the saved
    list — neither lives in git — so a deploy-driven restart would reconcile table `T`
    on the deploy's schedule instead of the operator's; that is the same operator-intent
    policy the re-applied units already follow with their was-active pre-state gate.
    `warp-failsafe` is a boot watchdog that sleeps ~75s before acting, so re-running it
    mid-deploy would stall the deploy and could revert live WARP routing on a healthy
    host. The rationale is pinned in the code and in `deploy/helpers/README.md`.
  - **The class of bug is now caught by CI, not by hand.**
    `tests/test_deploy_helper_registry_guard.py` cross-checks every `scripts/` file
    against the `/usr/local/sbin/<name>` references in `deploy/`, `scripts/` and `docs/`
    and fails — naming the install site — when one is installed without a registry
    entry, plus guard-the-guard cases proving the detector still catches the original
    miss and honours its documented exemption list.
  - **…and from the other end, so no file listing can filter it into silence.** That
    first scan starts from the `scripts/` listing, so a unit executing
    `/usr/local/sbin/<name>` with no `scripts/<name>` file is invisible to it and it
    reports green — the same blindness one level up. A second scan is anchored at the
    install site: every `/usr/local/sbin` path a shipped `deploy/*.service` or
    `deploy/*.timer` **executes** (`ExecStart=`, `ExecStop=` and the rest of the
    `Exec*=` family) and every one a `deploy/sudoers.d/*` fragment **grants** must be
    registered or carry an explicit, justified exemption; the failure names the
    unregistered helper and the exact unit line that executes it. The sudoers source
    covers `vpn-bot-warp-split-state` / `-apply`, which no unit executes at all. The
    allowlist is itself checked — a stub justification, an entry that is also
    registered, or one nothing references any more all fail — and the guard-the-guard
    cases replay the 2026-08-01 miss against the shipped units and sudoers rather than
    against synthetic text only.
  - **The "never re-applied" rule is now checked on behaviour, not on strings.** The
    intent test reads every `systemctl` call inside `install_out_of_repo_helpers` and
    fails unless the only re-applied units are the two whose input is git-derived
    (`warp-routes`, `vpnbot-hy2-warp-mark`) — so a split restart added later through a
    fresh variable is caught, which a name search would miss. The one remaining path
    that may touch `vpn-bot-warp-split.service` (the WARP oneshot reapply after an AWG
    interface recreation) is pinned to stay inside its was-active pre-state gate.

- **«Split routing off» came back after a reboot as a FULL tunnel — the exact opposite
  of what it says.** `vpn-bot-warp-split apply` honours the root-owned disabled marker
  by reconciling table `T` to empty, but the disabled branch only retracted the
  per-prefix `<prefix> dev out-warp` routes — its `awk` filter explicitly skipped
  `default`. That is fine when the operator toggles the switch on a settled host, and
  wrong on the boot path, where the unit runs after `awg-quick@out-warp` (`Table=auto`
  had just planted `default dev out-warp` in table `T`) and after `vpn-bot-warp-routes`
  (which had already swapped the NAT: dropped the direct
  `-s 10.0.0.0/24 -o <wan> -j MASQUERADE`, added `-o out-warp -j MASQUERADE`). The
  flush removed nothing that mattered, the tunnel default stayed, and every client
  kept egressing through WARP while the log announced "all direct".
  - **Fix — the disabled branch now reaches all-direct instead of describing it.** It
    retracts the table default alongside the per-prefix routes, and — because an empty
    table `T` alone would drop clients into `main` and out of the WAN device
    *un-masqueraded*, which is a hard outage rather than a leak — it first restores the
    direct `MASQUERADE` for the client subnet and the proxy source and the
    `awg0 <-> <wan>` FORWARD accepts, reusing the same idempotent `-C … || -A/-I`
    pattern as the enabled branch. NAT/FORWARD are installed *before* the routes are
    torn down (make-before-break), so there is no window in which a client packet
    leaves via the WAN device un-NATed.
  - The anti-loop `<endpoint>/32` pin, the `ip rules`, the marker itself and the saved
    prefix list are still untouched — "off" survives the reboot and "on" re-applies the
    list verbatim. The log line now names what it actually did.
  - The enabled branch is byte-for-byte unchanged and is pinned by a test asserting its
    full ordered privileged-command transcript. The boot scenario is covered on
    stateful `ip`/`iptables` stubs that assert the resulting system state (table `T`
    empty but for the anti-loop, both masquerades present, marker and list intact) and
    that a second apply changes nothing.

- **The deploy gate's own test suite hung on the production host, blocking Phase 1
  entirely.** `deploy.sh`'s crash-abort path read the bot unit's journal with no
  `-n` and no `--since`, then trimmed the result to 40 lines in the shell. That is
  O(journal): on the live host — 1 CPU, 961 MB RAM, a journal kept since 29 July and
  padded by a WARP-observer line every ~3s — `journalctl -u vpn-bot.service
  --no-pager -o cat` sat at 96–99% CPU and never finished. Because Phase 1 runs
  pytest as a gate, `tests/test_deploy_schema_gate.py::
  test_verify_aborts_early_when_bot_crash_loops` wedged there and no deploy could
  start. The path that hung is the one that runs *while the bot is already
  crash-looping*, so being slow there was never affordable.
  - **Fix — the cap is asked of `journalctl`.** `bot_journal_tail` now passes
    `-n "$lines"` (still `--since "$DEPLOY_START"` when a deploy window is known);
    `-n` makes journald seek to the tail and walk back N entries, which costs the
    same on a fresh host and on one with months of logs. Nothing is trimmed after
    the fact — no `$(...)`-then-`tail`, which reads exactly as much as before. As a
    bonus `-n` counts *entries*, so a multi-line traceback logged as one entry
    arrives whole instead of beheaded by a line-count trim. A non-numeric
    `CRASH_JOURNAL_LINES` falls back to 40 rather than making `journalctl` reject
    `-n` and (stderr silenced) print nothing at the one moment the dump matters.
    The only other `journalctl` in the script — the post-deploy log scan — was
    already bounded by `--since "$DEPLOY_START"` and is unchanged.
  - **Root cause of the green CI / red host split: the test was not hermetic.** The
    schema-gate harness stubbed `systemctl`, `sqlite3` and `sleep`, but installed a
    `journalctl` stub only when a test opted in — so the two crash-abort tests ran
    the host's real `journalctl` against the host's real `vpn-bot.service`. In a CI
    container that is an empty journal and a millisecond; on the deploy target it is
    the hang above. `journalctl` is now always stubbed, the stub records its argv and
    honours `-n` the way the real tool does (so "the dump is capped" cannot pass
    against a read-everything implementation), and the harness asserts on **every**
    recorded call that a cap was present.
  - **Guards.** A static check fails the build on any `journalctl` in `deploy.sh`
    carrying neither `-n` nor `--since`, scoped to that command's own arguments so a
    `| tail -n 40` on the same line does not launder it; it ships with its own
    guard-the-guard cases. An audit of every suite that sources `deploy.sh` through
    `DEPLOY_SELFTEST`, run by shadowing the host tools and recording what was
    actually executed, found `journalctl` to be the only leak — the rest were already
    fully stubbed.

- **Crash-loop on every deploy to a live v32 database: the baseline schema
  referenced a column only a migration adds.** `bootstrap()` runs `db/schema.sql`
  BEFORE the migration chain, so on an existing database its
  `CREATE TABLE IF NOT EXISTS` statements are no-ops and the columns later
  migrations add are simply not there yet. `schema.sql` nonetheless declared
  `CREATE UNIQUE INDEX … ON key_bundles(display_no)` — a column `_migrate_v33` adds
  — which raised `no such column: display_no` before `_migrate_v33` could run.
  On a clean database (every test, both CI runs) `CREATE TABLE` did create the
  column, so the bug was invisible until it hit a real v32 box: 17 restarts,
  schema stuck at 32, and the schema gate correctly rolling the deploy back.
  - **Fix — DDL now runs in two phases.** `db/schema.sql` keeps the baseline tables
    and seed rows and still runs first (the migrations assume those tables exist);
    every index moved to the new `db/indexes.sql`, executed AFTER the migrations,
    where both "all columns exist" and "the data has been cleaned up" hold on the
    fresh and the upgrade path alike. That also retires the five-index exception
    list that existed because those two conditions could not be met in the
    baseline, and makes every index re-ensured on each start — an index dropped by
    hand, or lost because a table-rebuild migration (v16/v17/v29) forgot to
    recreate it, now comes back on the next boot instead of being gone for good.
  - **Two more instances of the same class went with it:**
    `idx_announcement_batches_scheduled` (needs `scheduled_at`, added by the v16
    rebuild) and `idx_proxy_accesses_mtproto_fingerprint` (needs
    `secret_fingerprint`, added by the v9 rebuild) were the same latent bug for
    databases at v15 and v8.
  - **Coverage.** New `tests/test_schema_upgrade_path.py` replays committed
    snapshots of real old schemas (`tests/schema_snapshots/v29…v32.sql`, plus
    optional seed data) through `bootstrap()` and asserts the result is
    indistinguishable from a fresh bootstrap, with no rows lost and a second
    bootstrap changing nothing. It is version-agnostic: a new snapshot is one file,
    written by `scripts/dump_schema_snapshot.py`, and a guard test fails the build
    if the version being left behind was never captured. `tests/test_schema_drift.py`
    additionally fails if a `CREATE INDEX` reappears in the baseline.

- **`deploy.sh` waited out the full schema window while the bot crash-looped, then
  blamed the migration.** `NRestarts` was sampled exactly once, ~7s after start and
  therefore before the first crash, so a bot dying in `bootstrap()` always passed
  that check with `NRestarts=0`; the deploy then spent the entire
  `SCHEMA_WAIT_TIMEOUT` waiting for a schema bump a dying process was never going to
  make, and rolled back with "schema migration did not reach 33" — a true statement
  that pointed away from the traceback. The schema poll now checks `NRestarts` and
  `is-active` on every iteration, aborts on the first observed restart (or a `failed`
  unit) and dumps the last `journalctl -u vpn-bot` lines with the rollback. A ~3
  minute wait ending in the wrong diagnosis becomes a ~15s abort carrying the real
  error.

- **Root cause of the 2026-07-29 outage: a rollback that `chmod 700 /`.** Confirmed
  from the archive the previous deploy had written
  (`/var/backups/vpn-bot/backup-3a79aa6-20260729T131831.tar.gz`):

  ```
  drwx------ root/root       0  ./                            <- staging root mode, 0700
  drwxr-xr-x root/root       0  ./opt/vpn-service/data/
  -rw-r--r-- root/root  602112  ./opt/vpn-service/data/vpn.db
  ```

  The staging directory came from `mktemp -d`, which is `0700` by design, and
  `tar -czf … -C "$STAGE" .` records that mode on the archive's own `./` member. A root
  `tar -p -xzf … -C /` applies a `./` member's metadata to the extraction target —
  **`/` itself** — so unpacking the backup did `chmod 700 /` and every non-root unit
  died with `status=200/CHDIR`. The same extraction restored `vpn.db` as
  `root:root 0644`: world-readable secrets, plus `root`-owned WAL sidecars on the next
  open (see the entry below). Fixed in three independent places, so no single edit can
  bring it back:
  - **the archive is harmless at the source** — the staging root is created explicitly
    `0755` instead of inheriting `mktemp`'s `0700`, the staged data dir carries `0700`
    while every directory above it stays traversable, and the `sqlite3 .backup`
    snapshot is chowned to the reader user and tightened to `0600` *before* it is
    archived (it lands `root:root 0644`, the exact combination the restore put back);
  - **`--no-overwrite-dir` on every extraction into `/`** — it preserves the metadata of
    directories that already exist, so `/`, `/opt`, `/usr` and `/etc` are never touched
    whatever the archive claims. `deploy.sh` now has a single extraction function that
    carries the flag, the `docs/operations*.md` restore runbooks carry it too, and a
    test scans both so it cannot be dropped again. **Archives written before this fix
    still contain the `0700 ./` member — never unpack one without the flag;**
  - **a post-restore canary** (`assert_restore_permissions`) — after any restore it
    re-checks that others can still traverse `/` and every parent of the data dir, and
    that the data dir and `vpn.db*` still have the expected mode and owner. A mismatch
    is reported loudly, naming the path, the actual value, the expected one and the
    manual repair. It reports and never `chmod`s `/` itself: a script that repairs `/`
    by `chmod` is the bug class that caused the outage.

- **The last way to break the shared WAL database: a root-owned `vpn.db`.**
  `vpn-bot.service` runs as `root` while `vpnbot-hy2-auth.service` and
  `vpn-bot-subscription.service` run as `vpn-bot`, and all three open the same
  `/opt/vpn-service/data/vpn.db` in `journal_mode=WAL`. SQLite's `robustFchown()`
  gives the `-wal`/`-shm` sidecars the owner of the **main DB file**, so a
  `vpn-bot`-owned `vpn.db` is all the two readers need — no group-read, setgid or
  `UMask` scheme (`0600` owned by `vpn-bot` stays the tightest mode that works, and
  the privilege model is untouched). What was left unguarded was `vpn.db` **itself**
  turning `root`-owned — the root `tar -xzf … -C /` in `deploy.sh`'s never-yet-exercised
  rollback branch, a manual `cp`, or a DB created from scratch under root — after which
  the sidecars come out `root:root` and both readers die with
  `sqlite3.OperationalError: unable to open database file`. Now: a tracked helper
  (`scripts/vpn-bot-db-perms` → `/usr/local/sbin`) re-asserts `vpn-bot:vpn-bot` on the
  data dir (`0700`), `vpn.db`, `vpn.db-wal` and `vpn.db-shm` (`0600`) as
  `ExecStartPre=` of `vpn-bot.service`, i.e. at the exact moment the sidecars are
  recreated. It is idempotent (silent unless it actually changed something), a no-op
  when not run as root (in the non-root model the bot owns the files anyway), never
  creates the DB (a missing `vpn.db` is a valid first-run state), and — the lesson from
  the 2026-07-29 `chmod`-on-`/` incident — **refuses to run at all** if the resolved
  path is empty, `/`, relative, or outside the project data dir. `deploy.sh` registers
  it as a `required` out-of-repo helper (an absent copy is installed, unlike the
  WARP helpers, so the new `ExecStartPre` cannot fail `203/EXEC` on a clean host) and
  installs it before the unit install/start. Two new assertions make a wrong owner
  fatal instead of latent: one after every deploy, and one in the rollback branch right
  after the backup is unpacked — each naming the offending file, its actual owner and
  the expected one, and routing through the existing rollback path.

- **`warp-routes.service` self-check false-negative on conntrack-mark split
  routing.** The client subnet is steered into the WARP tunnel table by an fwmark
  that nftables sets **from conntrack** (`ct mark set meta mark`). The self-check
  probed that path with `ip route get … from <client> iif awg0` (and a
  `mark`-based variant), but `ip route get` is a **stateless** simulation with no
  conntrack state, so it could not reproduce a real packet's mark and reported the
  client egressing via `eth0` even while live traffic was demonstrably riding
  `out-warp` (its byte counters grew). That false negative triggered a destructive
  rollback and left the unit `failed` on a host where WARP actually worked. The
  client path is no longer simulated: the self-check now **observes the real data
  plane** — it samples the tunnel's byte counters (`/sys/class/net/out-warp/statistics`
  with an `awg show <iface> transfer` fallback) before and after a short interval,
  and counter growth while a live peer is connected confirms egress rides the
  tunnel. The live peer is read from `awg show <iface> latest-handshakes` (no
  hardcoded `10.0.0.4`), and when no client is connected the data-plane check is
  **skipped**, not failed (an idle tunnel is not a broken one). The still-correct,
  conntrack-independent checks are kept and retain their rollback teeth: the host
  must not be captured by the tunnel (`ip route get 1.1.1.1` + `warp=off` trace)
  and the narrow client rule plus tunnel-table default must be installed.
- **Anomaly detector false positives from one legitimate user.** The
  suspicious-key check counted distinct *raw source IPs*, so a single client
  whose LTE carrier rotates its address (many IPs in one block, e.g. six inside
  `91.79.3.0/24`) or who switches between mobile data and home Wi-Fi looked like
  key sharing. It now counts distinct **networks**: each IP is collapsed to its
  ASN via a local iptoasn database (`AS8359`, …) or, when the ASN is unknown, to
  its `/24`. The threshold moves to `ANOMALY_UNIQUE_NETS` (defaults to the now
  deprecated `ANOMALY_MIN_UNIQUE_IPS`, ≥3 networks) and the alert lists a grouped
  breakdown (`AS8359: 6 IP, AS25513: 1 IP`). Lookups are an in-memory `bisect`
  with no network call on the detector's hot path. New module `adapters/ip_asn.py`;
  the database is refreshed daily by `deploy/update-ip2asn.sh` +
  `deploy/vpn-bot-ip2asn.{service,timer}` (unprivileged, atomic, validated). No
  database schema change.
- **Admin panel silently did nothing when issuing a key to a blocked user.** In
  `admin_issue_user_selected`, the callback query was answered (dismissing the
  loading spinner) *before* the blocked-user check ran; when that check then
  raised, the error handler tried to answer the same callback a second time with
  the alert, which Telegram silently ignores — the admin saw no feedback at all.
  The handler now validates the chosen user first and answers the callback exactly
  once, so the "Нельзя выдать ключ заблокированному пользователю" alert actually
  shows. The same guard was added to the issue-confirmation step to close a related
  race where a user could be blocked between selection and confirmation.
- **«Создать ключ» → «Назад» from the main menu now returns to the main menu.**
  The create-key screen's back button was hard-wired to «Мои ключи», so entering
  it from the main-menu **➕ Создать ключ** button and pressing back dropped the
  user into the key list instead of back where they came from. The main-menu entry
  now carries a `keys:create:menu` marker and the screen routes its back button to
  the correct origin (main menu vs. the «My keys» list); the reply-keyboard entry
  likewise returns to the main menu.
- **Clearer "1 key = 1 device" FAQ wording.** The `faq_device` answer said sharing
  one key across devices *may* cause problems; in practice it always does (devices
  keep dropping each other's connection). Both locales now state the problem is
  guaranteed and advise creating a separate key per device.
- **Standardised WARP split-routes pagination.** In the admin WARP tunnel
  → settings → split-routes panel, the prev/next controls were replaced by a «·»
  placeholder dot on the first/last page, breaking the look of every other paginated
  list. The pager now mirrors the main-menu FAQ pagination: the prev/next button is
  simply omitted at the edges (no dot) and the page counter stays centred.
- **Server-status sparkline starts fresh on every open.** The detailed network
  history (the sparkline plus the avg/peak/trend derived from the same window) was
  retained between viewings, so re-opening the **Статус сервера** panel showed stale
  columns from a previous session. Opening the panel now resets the network-history
  window (`ServerStatusService.reset_network_history`) before the first render;
  detailed mode and the live auto-refresh tick are untouched.
- **Corrected & expanded the "How to connect" FAQ.** It claimed AWG "typically uses
  a `.conf` file", which is inaccurate — depending on the client, both AWG and Xray
  keys can be added by link/profile *or* by config file. The answer now says so,
  recommends concrete apps (AmneziaVPN for AWG, v2RayTun / Hiddify / NekoBox for
  Xray), and adds a paragraph advising users to keep several keys across different
  protocols/transports so a single one degrading under blocking doesn't cut them off.
- **"All systems operational" reassurance on the main menu.** Between the server-restart
  warning and the "Choose an action" line, the main menu now shows a ✅ "Все системы
  работают в штатном режиме" / "All systems operational" status line, so a healthy bot
  visibly says so instead of only ever surfacing warnings.

### Security

- **Every dependency bumped to its current stable release, clearing six `pip-audit`
  advisories.** The previously pinned set was reported vulnerable in two packages:
  `aiohttp` 3.14.1 → 3.14.3 fixes an out-of-bounds heap read in the C response parser
  (CVE-2026-69244), a WebSocket-upgrade request-smuggling edge case in the HTTP parsers
  (CVE-2026-69243) and acceptance of RSV1-compressed frames when `permessage-deflate`
  was never negotiated (CVE-2026-59881); `cryptography` 48.0.1 → 50.0.0 fixes a PKCS#7
  decryption oracle that leaked the recovered RSA length by both return value and
  timing (CVE-2026-69247), an exponential blowup when a chain repeats a self-signed
  certificate (CVE-2026-69249) and a name-constraint bypass where a wildcard SAN was
  accepted as covered by a narrower permitted DNS name (CVE-2026-69248). `make audit`
  now reports no known vulnerabilities. Also bumped: `aiogram` 3.29.1 → 3.30.0,
  `tzdata` 2026.2 → 2026.3, the whole transitive tree (`certifi`, `cffi`, `idna`,
  `yarl`, `typing-extensions`, `aiohappyeyeballs`, `annotated-types`), the dev
  toolchain (`mypy` 1.15.0 → 2.3.0, `ruff` 0.15.12 → 0.16.1, `pytest` 9.0.3 → 9.1.1,
  `pytest-asyncio` 1.3.0 → 1.4.0, `pip-audit` 2.10.0 → 2.10.1, `pip-tools` 7.5.3 →
  7.6.0), and the SHA-pinned CI actions (`actions/checkout` v6.0.3 → v7.0.1,
  `actions/setup-python` v6.2.0 → v7.0.0). `mypy --strict` and the suite pass unchanged
  on the new toolchain.
  - **`make upgrade-deps`** is a new target next to `update-hashes`: the same
    regeneration, but with `--upgrade`, so transitive dependencies actually move.
    Plain `update-hashes` honours the pins already in the output files, so on its own
    it re-locks the direct bumps and leaves the tree behind them stale — the reason a
    "bump everything" pass needs a separate target rather than a flag someone has to
    remember. Both now export `CUSTOM_COMPILE_COMMAND`, so the generated header keeps
    naming `make update-hashes` instead of churning to the raw `pip-compile` line.
  - **Two new preview rules are ignored, not adopted:** ruff 0.16 adds `RUF105`
    (`# noqa:` → `# ruff: ignore[...]`) and `RUF201` (rule names instead of codes in
    selectors), 69 findings between them. Both are pure suppression-syntax style with
    no behavioural effect, and adopting `ruff: ignore` would pin the repo to
    ruff >= 0.16, so the migration is left to its own PR.
  - **`test_constraints_file_pins_runtime_dependency_tree` now derives both sides
    from the files** instead of restating five `name==version` strings. The hardcoded
    list did not cover `tzdata`, and made every bump a two-place edit where the second
    place was the one that catches real drift.

## [2.1.0] — 2026-06-22

### Added

- **Off-site recovery bundle for full disaster recovery** — the scheduled off-site
  backup now sends a second encrypted document alongside the DB snapshot: a
  `vpnbot_recovery_*.tar.gz.enc` bundle containing `.env` plus the irreplaceable
  server-side secrets that are **not** in the database (Xray `config.json` with the
  REALITY private key + shortIds, the AWG `.conf` interface private key, managed
  MTProto secrets, and the WARP config). Without these a rebuilt server issues new
  keypairs and breaks every already-issued client. The bundle is assembled entirely
  in memory (no plaintext on disk), encrypted with the same `OFFSITE_BACKUP_ENCRYPTION_KEY`
  (so the existing 30-day TTL applies), and includes a `MANIFEST.json` recording each
  file's original absolute path, size, and sha256. Reads are best-effort: missing or
  unreadable sources are skipped and flagged in the manifest, so a partial bundle stays
  useful. Controlled by `OFFSITE_BACKUP_INCLUDE_CONFIGS` (default `true`) with an optional
  `OFFSITE_BACKUP_ENV_PATH` override; the existing `*.db.enc` backup format is unchanged.
  Both the scheduler and the admin **💾 Бэкап БД** button now deliver both artifacts.

- **Maintenance mode + banner for users during works** — a superadmin can put the
  bot into maintenance from the admin panel (**🛠 Режим обслуживания**). While it
  is on, every non-superadmin update is short-circuited by a new outer
  `MaintenanceModeMiddleware` (registered ahead of the blocked-user gate) that
  replies with a banner instead of handling the request; superadmins (identified
  by `ADMIN_IDS`) keep full access so they can carry out the works. Enabling
  prompts for an optional custom banner (FSM step; "No text" uses an i18n default),
  and both enabling and disabling push a one-off broadcast to all eligible users
  via the new best-effort `AnnouncementService.send_text_to_all` (same recipient
  pagination / rate-limiting as announcements). The flag is persisted in a new
  single-row `maintenance_settings` table (schema v25, mirrors
  `server_status_settings`) and restored into an in-memory snapshot at startup, so
  the gate survives restarts and costs zero DB reads while maintenance is off. The
  custom banner is HTML-escaped at a single choke point (`MaintenanceService.banner_text`)
  before it reaches any HTML-rendered surface. New i18n keys were added to both locales.

- **"Server status" panel shows the hypervisor's CPU share next to CPU usage** —
  the `⚙️ CPU` line now appends, in parentheses after the ordinary CPU%, the
  percentage of CPU time stolen by the hypervisor (the `/proc/stat` "steal"
  counter), e.g. `⚙️ CPU: 8.3% (гипервизор: 2.4%)`. The figure is sampled and
  smoothed alongside the regular CPU% (same averaging window and availability),
  defaults to 0.0% on bare metal / kernels without a steal field, and is hidden
  entirely when CPU is unavailable. It is shown only here — no other panel
  surfaces it. A new `server_status_cpu_hypervisor` i18n key was added to both
  locales.

- **"Server status" panel shows the snapshot time as a freshness indicator** —
  the title line now carries an italic "обновлено HH:MM:SS" ("updated HH:MM:SS")
  mark (UTC, matching the dashboard). The timestamp is stamped on the
  `ServerStatus` snapshot at *sampling* time by the background sampler (new
  injectable `wall_clock`), not computed at render time, so if the sampler stalls
  or Telegram stops delivering edits the mark freezes alongside the data instead
  of ticking on stale numbers. A new `server_status_updated_at` i18n key was added
  to both locales; a cold cache (no timestamp yet) renders no mark.

- **Live-updating "Server status" panel** — the admin **📊 Статус сервера** card
  now refreshes itself in place about once a second (`LiveRefreshManager`) so CPU,
  RAM, disk and network read in real time without tapping **Refresh**. Each open
  card is capped at one hour of auto-refresh; when the cap elapses the card falls
  back to the admin panel so an abandoned panel stops sampling `/proc` and editing
  the message. Navigating away (the card's **Back** button → `admin:panel`)
  cancels the loop immediately, and re-opening the panel restarts the timer. A new
  `edit_message_for_refresh` helper edits the card in place without ever
  re-posting a fresh message, so a deleted card simply ends its loop.

### Changed

- **"Server status" detailed view reworks the load-average line, the disk row
  and the network sparkline.** Three independent tweaks to the panel:
  - *Load average shown as percentages.* The `📈 Средняя нагрузка (1/5/15м)` line
    now renders all three figures as a percentage of total CPU capacity
    (`load ÷ cpu_count × 100`, so 100% == every core fully busy) instead of the
    raw kernel run-queue numbers, and the trailing `(N% / M CPU)` parenthetical is
    dropped — each window already carries its own percentage. When the CPU count
    is unknown it falls back to the raw figures.
  - *Disk progress bar removed.* The `💾 Диск` row keeps its "used / total" text
    but no longer draws the 10-cell usage bar (CPU and RAM bars are unchanged).
  - *Sparkline widened to 20 columns and re-bucketed per render.* The network
    sparkline is no longer a sliding-window downsample recomputed every sampler
    tick (which let one sampled second drift across several columns over time).
    Instead each Telegram render flushes one column: the per-second samples
    gathered since the previous render are averaged into a single bucket, frozen
    into a 20-wide rolling window, and the accumulator reset — so every sampled
    second feeds exactly one column. At the panel's 3s render cadence the 20
    columns span ≈ the last minute, matching the avg/peak/trend history window.
    The unused `_downsample` helper was removed.

- **"Server status" network avg/peak/trend now share the sparkline's window.**
  The detailed `📥/📤 сред … макс …` figures (and their `↑/↓/→` trend arrows) were
  computed from a separate per-second 60-sample history (`_history`) updated on
  every sampler tick, while the sparkline was rebuilt per Telegram render — so the
  two could describe slightly different minutes and update on different clocks.
  The avg/peak/trend are now derived per render from the **same** per-direction
  render buckets that build the sparkline (`net_in_avg`/`net_out_avg` as the bucket
  means, `…_peak` as the bucket maxima, trends over the bucket series), so all four
  read off one identical, render-synchronized ≈minute and move together on each
  refresh. The peak therefore matches the tallest sparkline column rather than a
  single un-bucketed second. The now-redundant `_history` deque and `_HISTORY_LEN`
  constant were removed; with no net-available column yet the block reads "no data".

- **First render of the "Server status" panel also honours Telegram 429
  back-off** — the panel's initial open goes through `safe_edit_message_text`
  (not the auto-refresh path), which previously caught only `TelegramBadRequest`
  and let `TelegramRetryAfter` (HTTP 429) escape to the callback error handler.
  It now waits the server-provided `retry_after` (clamped to the same 5s ceiling)
  and retries the edit once; if the flood persists it leaves the message
  unchanged and returns "not applied" rather than re-posting a duplicate card —
  the auto-refresh loop, which also honours 429, fills the original message in
  within ~1s. The existing `safe_edit_message_text` branches (not-modified,
  edit-unavailable re-post, raise) are unchanged.

- **"Server status" panel refreshes once a second and honours Telegram 429
  back-off** — the auto-refresh cadence (`LiveRefreshManager` default interval)
  drops from 2s to **1s**. The render no longer blocks (the snapshot is served
  from the background sampler's cache), so the only remaining limit is Telegram's
  edit rate. To make a 1s cadence safe, `edit_message_for_refresh` now catches
  `TelegramRetryAfter` (HTTP 429): it waits the server-provided `retry_after`
  (clamped to a 5s ceiling so a pathological value cannot park the loop), retries
  the edit exactly once, and — if the flood persists — keeps the card alive and
  lets the next tick try again instead of spinning on retries. Previously
  `TelegramRetryAfter` (a sibling of `TelegramBadRequest`, not a subclass) slipped
  past the helper into the loop's generic handler, so the back-off was ignored and
  the bot kept hammering the rate limit. The back-off stays local to the
  Telegram-specific helper; `LiveRefreshManager` remains generic. The panel
  lifetime cap (one hour) and the sampler interval (1s) are unchanged.

- **Continuous background sampling for the "Server status" panel** — host
  metrics are now collected by a single always-on sampler (`ServerStatusService.run`,
  started in `main.py`) instead of each render taking its own blocking two-reading
  sample. The previous design slept ~1s inside every `snapshot()` and measured only
  the `[t, t+1]` window per 2s refresh tick, so every other second of CPU/network
  activity went unobserved (a "blind second"). The sampler now reuses each reading
  as the next window's baseline, so measurement windows abut edge-to-edge with no
  gap, network speed is divided by the actually-elapsed Δt, and `snapshot()` returns
  the latest cached reading instantly (no blocking sleep on the render path). RAM and
  disk are read live each tick; before the first rate is available CPU/network render
  as "no data" while RAM/disk show immediately. Graceful degradation on unreadable
  `/proc` is unchanged, and no new dependencies were added (stdlib + `/proc` only).

- **Server-status disk metric now reports used space instead of free** — the
  **💾 Диск** line reads `{used} GB занято из {total} GB` (`{used} GB used of
  {total} GB` in English), derived from a new `ServerStatus.disk_used_gb`
  (`total − free`, clamped at zero), matching how operators expect disk usage to
  be shown.

## [2.0.0] — 2026-06-20

### Added

- **Background Xray traffic-stats collector** — a new `refresh_all_xray` loop
  keeps the dashboard's Xray traffic fresh, mirroring the existing AWG collector
  (`XRAY_STATS_INTERVAL`, default `60s`, `0` disables). `xray api statsquery` is
  read without `-reset` (whose Xray default is `false`), so the query is
  non-destructive: reading one key's counters never zeroes another's. Manual stat
  views (`refresh_for_actor`, `list_for_superadmin`) therefore poll Xray live, just
  like AWG, and stay fresh even when `XRAY_STATS_INTERVAL=0`; the loop only keeps
  the cache warm between manual views. Because `statsquery` returns the whole
  fleet's counters in one call, the loop still captures every key in a single
  `statsquery` per cycle (paginating the DB read into one `refresh_views` call).
  Concurrent refreshes are serialised on `_refresh_lock` so a stale snapshot can
  never overwrite a fresher one.

- **WARP split-routing on/off/restart toggle** — the **Enable / Disable /
  Restart** buttons in the «Outbound IP masking» panel now control the selective
  split **routes** in the dynamic tunnel table `T`, not the tunnel process or
  interface (which stay owned by systemd — the observer model is intact, so the
  previously no-op buttons gain real meaning). **Disable** reconciles table `T`
  to empty (retracts only the `<prefix> dev out-warp` routes → all traffic
  direct) and writes a root-owned marker; the saved list, the anti-loop endpoint
  route, `ip rules` and NAT/FORWARD are left untouched. **Enable** clears the
  marker and reconciles table `T` back to the saved list; **Restart** flushes
  then re-applies (final state: enabled). The state is persistent — a new
  `scripts/vpnbot-warp-split` boot-honour reconciles table `T` to empty whenever
  the marker is present, so an "off" state survives a reboot. All table-`T`
  mutation goes through a new privileged helper `scripts/vpnbot-warp-split-state`
  (`on|off|restart|status`, sudoers-pinned per verb, no wildcard); the bot never
  calls `ip`/`awg`/`iptables`. The panel's Tunnel (observer) and Routes (marker
  intent + actual table `T`) lines come from `WarpSplitManager.status()`, which
  never raises and surfaces an intent/reality drift as a warning. New settings
  `WARP_SPLIT_STATE_HELPER_PATH` / `WARP_SPLIT_DISABLED_MARKER_PATH`,
  `WarpSplitManager.enable()/disable()/restart_routes()/status()`, plus
  `tests/test_warp_split_state.py` and `tests/test_warp_panel_ui.py`.
- **WARP Split-routes entry moved into «WARP Settings»** — the **🌐 Split routes**
  button now lives in the ⚙️ Settings sub-panel (next to Replace/Delete config),
  not on the main WARP panel; the Split panel's Back button returns to Settings.
  The Split panel itself, its `/warp_split_*` commands and config-management
  buttons are unchanged.
- **WARP split-list GUI** — the selective-split prefix list can now be managed
  with inline buttons inside the existing **WARP tunnel** admin section, in
  addition to the `/warp_split_*` commands (which keep working unchanged). A new
  **🌐 Split routes** button opens a paginated panel (≈8 prefixes per page, each
  with a 🗑 button), plus **➕ Add** (FSM: send one or more IPv4 CIDRs by
  space/comma/newline, parsed per-line into added / dup / rejected reports),
  **🔄 Apply** (re-applies the current list), and per-prefix delete with a
  Yes/No confirmation step. Pure presentation: every mutation goes through
  `WarpSplitManager` (`process_*_tokens` + `apply_list`) exactly as the commands
  do — the UI adds no `ip`/`iptables`/file-write/helper logic. Every callback and
  the FSM input handler is superadmin-gated server-side (never relies on a hidden
  button), manager refusals (guard-reject, del-to-empty, helper failure) are
  shown in the panel without crashing, and the FSM state is always cleared after
  add/cancel. New components: `bot/handlers/admin_warp_split_ui.py`,
  `bot/keyboards/warp_split_keyboard.py`, the `WarpSplitStates` FSM group, the
  `btn_warp_split` i18n key (ru/en), and `tests/test_warp_split_ui.py`.

- **WARP split-list bot control** — admins can now manage the selective-split
  prefix list (`/etc/vpnbot/warp-split.list`) directly from Telegram without
  touching the server. Four new commands (superadmin-only):

  - `/warp_split_add <cidr…>` — add one or more IPv4 CIDRs; tokens may be
    separated by spaces, commas or newlines. Mask is mandatory (bare IPs are
    rejected with a `/32` hint). Host bits are silently corrected and the
    normalisation is reported (`1.2.3.4/24 → 1.2.3.0/24`). Guard-list rejects:
    `0.0.0.0/0` (suggests full-tunnel toggle), AWG client subnet (from
    `AWG_NETWORK`), WARP tunnel range `172.16.0.0/12`, loopback, link-local,
    multicast, server's own `eth0` subnet (runtime-detected). Duplicates are
    skipped. The entire batch is applied in one helper call (one service restart).

  - `/warp_split_del <cidr…>` — remove one or more CIDRs. Refuses if removal
    would empty the list (suggests using the WARP toggle or a sentinel prefix).

  - `/warp_split_list` — show current list sorted by network address + count.

  - `/warp_split_reload` — re-apply the current file without changing it
    (recovery after manual edits or after a service restart failure).

  **Architecture:** the bot is a thin controller — it reads the list file
  directly (0644) and writes exclusively via the new privileged helper
  `vpnbot-warp-split-apply` (root:root 0755, sudoers grant scoped to that
  binary only). The bot never calls `ip`/`iptables`/`awg-quick`.

  New components:
  - `scripts/vpnbot-warp-split-apply` — privileged helper: reads CIDR list
    from stdin, validates every non-comment line with `python3 ipaddress`
    (IPv4-only, mask required, strict CIDR), writes `/etc/vpnbot/warp-split.list`
    atomically (temp + `mv` rename, same fs), restarts `vpnbot-warp-split`.
    Empty stdin or any invalid line → `exit 1`, nothing written.
  - `warp/split_manager.py` — `WarpSplitManager` class: reads list, validates
    tokens (normalisation + guards), computes add/del diffs, calls the helper
    via `PrivilegedHelperRunner` (always sudo).
  - `bot/handlers/admin_warp_split.py` — four command handlers.
  - `deploy/sudoers.d/vpnbot.example` updated: new `VPNBOT_WARP_SPLIT` alias
    scoped to `/usr/local/sbin/vpnbot-warp-split-apply` (no wildcards needed —
    list goes over stdin).
  - `deploy/setup-nonroot-helper-mode.sh` updated: installs the new helper to
    `/usr/local/sbin/`.
  - `deploy/check-nonroot-helper-mode.py` updated: `vpnbot-warp-split-apply`
    added to `WARP_HELPERS` so the preflight checker flags a missing install.
  - Two new settings: `WARP_SPLIT_LIST_PATH` (default
    `/etc/vpnbot/warp-split.list`) and `WARP_SPLIT_APPLY_HELPER_PATH` (default
    `/usr/local/sbin/vpnbot-warp-split-apply`).
  - `pyproject.toml`: `pythonpath = ["."]` added to `[tool.pytest.ini_options]`
    so project-module imports work when running `pytest` directly (not only via
    `python -m pytest`).

  **Tests** (`tests/test_warp_split_bot_control.py`, 52 cases):
  - CIDR parsing/normalisation/guard/dedup matrix
  - Helper: valid list, empty stdin abort, garbage-line abort, IPv6 abort, bare-IP
    abort, comments/blanks pass-through, atomicity (no temp file leaked), overwrite
  - Sudoers: grant present, NOPASSWD set, no wildcards on the helper
  - check-nonroot expects the helper
  - Invariant: no `subprocess.run(["ip"…])` in `bot/` or `warp/` code

- **WARP post-activation layer: selective-split and boot-failsafe** — two additive
  scripts and systemd units on top of the full-tunnel base from #160, codified from
  the server-tested configuration:
  - `scripts/vpnbot-warp-split` / `deploy/vpnbot-warp-split.service` — selective
    routing: instead of a single `default dev out-warp` in the tunnel table, the
    script removes that default and adds one `ip route replace <prefix> dev out-warp
    table T` per line in `/etc/vpnbot/warp-split.list`; unlisted traffic egresses
    directly via `eth0`. An explicit `/32` anti-loop pin for the WARP endpoint is
    always installed in table T. Direct-path NAT (`MASQUERADE -s <client_net|proxy>
    -o eth0`) and the awg0↔eth0 FORWARD rules are added on apply and removed on
    revert. The script is safe-by-default: it aborts without touching any routes when
    the list is empty/missing or the fwmark is off (`tunnel down?`). `ip rule` entries
    remain owned by `warp-routes` — this script never touches them. The unit is
    `Type=oneshot RemainAfterExit PartOf=warp-routes.service` and requires the list
    file to exist (`ConditionPathExists`). Rollback to full-tunnel: `systemctl disable
    --now vpnbot-warp-split` + reboot.
  - `scripts/warp-failsafe` / `deploy/warp-failsafe.service` — boot watchdog: waits
    `WARP_FAILSAFE_DELAY` seconds (default 75) for the tunnel to settle, then checks
    whether host egress is on `eth0`; if not (the flip broke SSH), it stops
    `warp-routes.service` + `awg-quick@out-warp.service`, brings the interface down,
    and strips the host-bypass rules so the host falls back to the direct path and SSH
    returns. No-op when healthy (logs "healthy, no action"). `Type=oneshot
    After=warp-routes.service`.
  - `deploy/warp-split.list.example` — representative list with Telegram, Google,
    GitHub, and Cloudflare broad ranges; comments explain why narrow `/32` picks miss
    round-robin CDNs and why the WARP endpoint must not be listed.
  - `deploy/setup-nonroot-helper-mode.sh` updated: installs both scripts to
    `/usr/local/sbin`, both unit files to `/etc/systemd/system`, reloads daemon,
    manages the danted drop-in (`vpnbot-warp.conf`), removes the stale
    `10-after-warp.conf`, and creates `/etc/vpnbot/` — but does NOT auto-enable
    either unit (operator enables via the WARP activation runbook in README).
  All env-knobs (`WARP_IFACE`, `WAN_DEV`, `WARP_PROXY_SRC`, `WARP_CLIENT_NET`,
  `WARP_ENDPOINT_IP`, `WARP_SPLIT_LIST`, `WARP_FAILSAFE_DELAY`) are the only
  points of configuration. Code from #160 is untouched.

- **WARP proxy egress: the local proxies (Dante/Xray/MTProto) can now egress
  through the tunnel too, masking their outbound IP like the AWG clients'** — a
  local proxy cannot be matched by source subnet (its packets carry the host's real
  IP, and `MASQUERADE -o out-warp` does not rewrite locally-generated,
  fwmark-rerouted packets), so the inner source is made equal to the tunnel IP
  (read from the config's `[Interface] Address`, never hardcoded) two ways:
  - **Source-bind daemons** (Dante `external`, Xray `sendThrough`) already egress
    with `src == tunnel-ip`; `vpnbot-warp-routes` adds a single
    `ip rule from <tunnel-ip> lookup <T>` (priority `999`) and needs **no** NAT.
  - **MTProto/mtg** cannot source-bind, so it is cgroup-marked (`fwmark 0x2`,
    priority `998`) and given an **explicit SNAT** to the tunnel IP, inserted
    *above* the broad `out-warp` MASQUERADE. The step runs only when the mtproxy
    unit exists and is idempotent/safe when it is absent; the cgroup-match (which
    needs the running cgroup) is re-asserted from the unit drop-in
    `deploy/mtproxy-warp.conf` via a privileged `ExecStartPost` once mtg is up.
  Xray's `config.json` is rewritten by the bot, so the freedom outbound's
  `"sendThrough": "<tunnel-ip>"` is re-emitted on **every** config write (gated by
  the new `WARP_PROXY_EGRESS` flag; only the outbound is touched, so the hybrid
  REALITY/XHTTP inbounds are unaffected, and non-WARP deploys are unchanged). Dante's
  `external:` is a manual `danted.conf` prerequisite (it is not bot-managed);
  `deploy/danted-warp.conf` and `deploy/mtproxy-warp.conf` order the daemons after
  the tunnel is up. `vpnbot-warp-routes` gains idempotent `proxy-add`/`proxy-del`
  sub-actions. Activation is a deliberate, reboot-guarded manual runbook (see
  README "WARP proxy egress"); the host is never placed in the tunnel.

- **WARP egress now diverts the AmneziaWG client subnet through the tunnel via
  the production-proven `Table = auto` recipe** — `vpnbot-warp-routes` was
  rewritten to match the manually-debugged working scheme and replace the previous
  table-`200` policy-routing implementation, which created a routing loop (the
  server hung). The tunnel is now brought up by `awg-quick@out-warp` with
  `Table = auto` (the install helper forces it; the old `Table = off` is what broke
  routing), which sets an fwmark on the WG socket and creates a **dynamic** routing
  table (read at runtime from `awg show out-warp fwmark`, never hardcoded). `add`
  then: strips the awg-quick host-bypass immediately so the host (SSH, the bot,
  apt) never enters the tunnel; installs a single narrow `from 10.0.0.0/24 lookup
  <T>` rule (priority 1000); pins the WARP endpoint (read at runtime) to the real
  WAN gateway in both the main and the tunnel table (anti-loop); swaps the NAT to
  `MASQUERADE -o out-warp` (dropping any direct client masquerade); inserts the
  `FORWARD` accepts above UFW; and sets `rp_filter=2`. It finishes with a
  self-check (host egress NOT tunneled + client routed via `out-warp`) and rolls
  back to direct client egress on failure. `del` reverses everything, restores the
  direct WAN masquerade for the client subnet and is safe on a clean system; it
  never restores the host-bypass. The install helper also symlinks
  `/etc/amnezia/amneziawg/out-warp.conf` so `awg-quick@out-warp` resolves the
  config by name, and `deploy/setup-nonroot-helper-mode.sh` now installs the four
  WARP helpers (previously omitted, so a `git reset` deploy left a stale
  `/usr/local/sbin/vpnbot-warp-routes`). `deploy/warp-routes.service` (oneshot,
  bound to `awg-quick@out-warp`, ordered after `awg-quick@awg0`) applies it at
  boot. Every add step is idempotent. Forwarding Dante/Xray/MTProto through WARP is
  intentionally out of scope here — only AmneziaWG clients are diverted.
- **Second VLESS transport — VLESS (HTTP) over XHTTP+REALITY** — key creation now
  has two steps: choose protocol (`AmneziaWG 2.0` / `VLESS`), then for VLESS choose
  transport (`VLESS (TCP)` / `VLESS (HTTP)`). `VLESS (TCP)` keys live only in the
  existing `vless-in` inbound (raw/TCP, `flow=xtls-rprx-vision`, port 443);
  `VLESS (HTTP)` keys live only in a separate `vless-xhttp-reality` inbound (XHTTP,
  no flow, port 8443). Each key belongs to exactly one inbound; deletion and link
  regeneration are routed by the key's saved transport. The XHTTP client link uses
  `type=xhttp` with the same REALITY `pbk`/`sni`/`sid` and never carries `flow`.
  Existing keys are labelled `VLESS (TCP)` and keep working unchanged. Gated behind
  `XRAY_XHTTP_ENABLED` (default off) — when disabled the bot behaves exactly as
  before. Adds settings `XRAY_XHTTP_ENABLED`, `XRAY_XHTTP_INBOUND_TAG`,
  `XRAY_XHTTP_PORT`, `XRAY_XHTTP_PATH`, `XRAY_XHTTP_MODE`, a `transport` column on
  `vpn_keys` (migration v23, backfilled to `tcp`), and a second `XrayConfigAdapter`
  bound to the XHTTP inbound tag. Server-side inbound seeding is documented in
  `docs/xray-xhttp-inbound.md`.

### Changed

- **WARP interface and routes now have a single owner (systemd); the bot's health
  monitor became a pure observer** — previously both `warp-routes.service` (at boot)
  and the bot's `WarpHealthMonitor` managed the same `ip rule`/`ip route` entries, so
  a flaky ICMP probe in the monitor would tear down routes the service had installed,
  producing a recovered → add → fail → del → down flap every ~30–60 s and spamming
  admins. A new **observer mode** (`WARP_MONITOR_OBSERVER_MODE`, default `true`) makes
  the monitor only probe the tunnel, persist state and notify admins on a real
  up→down/down→up change — it never runs `awg-quick`, `ip route` or `ip rule`.
  Enabling/disabling the WARP toggle now starts/stops only the observer monitor, so
  toggling it off no longer drops the tunnel or wipes the routes. The interface is
  brought up by `awg-quick@out-warp.service`; `warp-routes.service` is now bound to it
  (`Requires=`/`After=`/`PartOf=awg-quick@out-warp.service`) so routes are applied only
  after the interface is up and re-applied on restart. The fail threshold is now
  configurable and raised to `4` (`WARP_MONITOR_FAIL_THRESHOLD`, plus
  `WARP_MONITOR_SUCCESS_THRESHOLD`, default `3`) so a single dropped probe can't raise
  a false alarm. Set `WARP_MONITOR_OBSERVER_MODE=false` to restore the legacy
  bot-managed behaviour.

- **VLESS (HTTP) now rides vless-in's REALITY via an XHTTP fallback dest** — the
  XHTTP transport was retopologised on the server: `vless-in` (:443) terminates
  REALITY/TLS and forwards by path to an internal `vless-xhttp-reality` inbound,
  which is the fallback dest and now carries `security: none` (no REALITY of its
  own, only the http `clients[]`). The http-key code is realigned to that layout:
  the VLESS (HTTP) link is a hybrid of the TCP link — same `pbk`/`sni`/`sid`/`fp`
  and the same public `:443` (`XRAY_PUBLIC_PORT`), differing only in `type=xhttp` /
  `path` / `mode=stream-one` and never carrying `flow`. The XHTTP `XrayConfigAdapter`
  is now built from VLESS *presence* (not REALITY) and runs with `require_reality=
  False`: it provisions/revokes UUIDs only in `vless-xhttp-reality`'s `clients[]`
  (never `vless-in`) and never manages REALITY shortIds there. `XRAY_XHTTP_PORT` is
  retained for back-compat but no longer used to build links; `XRAY_XHTTP_MODE`
  default is now `stream-one`. TCP and AWG key issuance/revocation are unchanged.
- **WARP module repositioned as outbound-IP masking (was "Telegram routing")** —
  the optional WARP module is now presented as a way to hide the server's outbound
  IP for selected "spy" applications (chosen via the config's `AllowedIPs`), not as
  a Telegram-only feature. All Telegram wording was removed from the module's UI
  (panel title `📡 Сокрытие outbound IP` / `📡 Outbound IP masking`, intro and
  upload prompt), docstrings, READMEs, `.env.example`, sudoers/helper docs. The
  interface and file paths were renamed `tg-warp` → `out-warp`
  (`/etc/amnezia/out-warp.conf`, `/etc/amnezia/out-warp-routes.list`), updating the
  helper scripts, the `VPNBOT_WARP` sudoers alias, the `warp_settings` defaults
  (schema/migration v20 docs), and the `WARP_CONFIG_PATH`/`WARP_INTERFACE` defaults.
  **Breaking for existing deployments that adopt the new names:** reinstall the
  `vpnbot-warp-*` helpers, update `/etc/sudoers.d/vpnbot` to the new `out-warp`
  entries, and re-upload the WARP config. Deployments that keep their current
  sudoers and stored `interface_name`/`config_path` (still `tg-warp`) continue to
  work unchanged.
- **AWG config file lifecycle** — the «Показать конфиг» button no longer sends a
  duplicate `.conf` file when one is already on screen for that key (it shows a
  «Файл конфигурации уже отправлен.» toast instead), and tapping any other button
  on the key card now removes the previously sent config-file message. A new
  `ConfigDocumentCleanupMiddleware` performs the cleanup for every callback except
  «show config», and the just-sent file is tracked in FSM state by the create,
  admin-issue, and show-config flows.
- **VLESS (HTTP) management decoupled from the feature flag** — managing an
  already-issued `VLESS (HTTP)` key (revoke / delete / reconcile) no longer depends
  on `XRAY_XHTTP_ENABLED`. The second `XrayConfigAdapter` is now built from the
  actual presence of the XHTTP inbound in `config.json`, so turning the flag back
  off can never strand live http keys as unrevocable. `XRAY_XHTTP_ENABLED` now
  gates only the issuance of *new* http keys (the UI button + a create guard), and
  with XHTTP disabled the VLESS button goes straight to TCP key creation instead of
  a single-option transport step. With the flag off and no XHTTP inbound the bot
  behaves exactly as before.
- **Unified VLESS key label** — the config header and stored `display_name` now read
  `VLESS (TCP)` / `VLESS (HTTP)` (matching the key list) instead of `Xray`.

### Removed

- **Legacy `tg-warp` cleanup** — the WARP interface and its on-disk files were
  renamed `tg-warp` → `out-warp` (the active path is `awg-quick@out-warp` + the
  `vpnbot-warp-routes`/`-split`/`warp-failsafe` layer from #160/#161, and every
  repo helper already targets `out-warp`). Servers upgraded across that rename
  still carried orphaned `/etc/amnezia/tg-warp.conf` (with a stale `PrivateKey`)
  and `tg-warp-routes.list`. `deploy/setup-nonroot-helper-mode.sh` now removes
  both with an idempotent `rm -if-exists` (modelled on the existing danted
  `10-after-warp.conf` cleanup). The active `out-warp.conf` (+ its
  `amneziawg/out-warp.conf` symlink and `.WORKING` backup) and `out-warp-routes.list`
  are never touched. The remaining `tg-warp` mentions in this changelog are
  historical and intentionally kept.

### Fixed

- **WARP selective-split: removed prefixes kept routing through WARP until reboot**
  — `vpnbot-warp-split apply` was additive: it added a `<prefix> dev out-warp` route
  in the dynamic tunnel table for every listed prefix but never removed the ones
  that had been deleted from `/etc/vpnbot/warp-split.list`. So `/warp_split_del`
  dropped the prefix from the file and restarted the service, yet the stale route
  lingered (`restart` = `revert` + `apply`, and neither flushed it). `apply` now
  reconciles the table against the list: it enumerates the script-managed per-prefix
  routes (`<prefix> dev out-warp`) in the tunnel table and `ip route del`s the ones
  no longer listed, then `ip route replace`s the wanted ones (idempotent, no flap on
  still-listed prefixes). Only `dev out-warp` per-prefix routes are touched — the
  anti-loop endpoint pin (`162.159.195.1/32 via <gw> dev eth0`), `ip rule`s, NAT and
  FORWARD rules from the full-tunnel layer are left untouched, and the dynamic table
  number is still read from `awg show out-warp fwmark`. An empty/missing list still
  aborts safely (refuses to blackhole).

- `XRAY_XHTTP_INBOUND_TAG` colliding with `XRAY_INBOUND_TAG` (or left empty) while
  `XRAY_XHTTP_ENABLED=true` is now rejected at startup in `load_settings` instead of
  lazily on the first key issuance. A startup diagnostic also logs loudly when
  `VLESS (HTTP)` keys exist in the DB but their XHTTP inbound is absent, so the
  operator knows they are unmanageable until the inbound is restored.

### Security

- **Upgraded `aiohttp` 3.13.5 → 3.14.1, `aiogram` 3.27.0 → 3.29.0, and
  `cryptography` 46.0.7 → 48.0.1 to clear all outstanding `pip-audit` advisories.**
  `aiohttp` 3.14.1 fixes nine CVEs (CVE-2026-50269, -54273, -54276, -54277,
  -54278, -54279, -54280, plus the two previously VEX-deferred CVE-2026-34993 /
  CVE-2026-47265); adopting it required raising the `aiogram` cap, which 3.29.0
  does (`aiohttp<3.15`). `cryptography` 48.0.1 fixes GHSA-537c-gmf6-5ccf (High —
  OpenSSL out-of-bounds read bundled in the wheels). The `PIP_AUDIT_IGNORES` VEX
  list in the `Makefile` is now removed — `make audit` runs with no exceptions and
  reports no known vulnerabilities. Hashed constraint sets were regenerated and the
  un-hashed mirror re-synced.

## [1.3.0] — 2026-06-04

### Added

- **Live admin dashboard** — new «📊 Дашборд» button in the admin panel opens a
  single auto-refreshable message with six stat blocks: 👥 Users (role breakdown,
  new in 7/30 d, active keys, pending requests), 🔑 VPN keys (active Xray/AWG,
  expiring in 7/30 d, stale, average per user), 📊 Traffic (totals Xray/AWG,
  per-key average, Top-5 users), 🌐 Proxy (active SOCKS5/MTProto, stale), ⚙️
  System (backend status, WARP, DB size, last backup time), 📋 Activity (audit
  24 h/7 d, announcements in 30 d, last 3 actions). All 17 data sources are
  queried in parallel via `asyncio.gather`. Adds `repositories/dashboard.py`,
  `services/dashboard.py`, and `bot/handlers/admin_dashboard.py`. (#132)
- **WARP tunnel Telegram alerts** — `WarpHealthMonitor` now fires optional
  `on_tunnel_down` / `on_tunnel_recovered` callbacks on every route-state
  transition; `WarpManager` wires them to send a dismissible inline alert to all
  admins (🔴 tunnel down / 🟢 recovered). The alert message is deleted when the
  admin taps «✅ Понял». (#134)

### Changed

- **Usage rules formatting** — removed the blank line between the «ПРАВИЛА
  ПОЛЬЗОВАНИЯ:» header and the first prohibition icon, making the block more
  compact. (#133)
- **Dashboard layout** — Top-5 traffic users and recent audit actions are now
  displayed in a column (one entry per line) instead of a pipe-separated single
  line. (#148)
- **Server restart notice** — schedule wording updated from «по чётным числам» to
  «по числам, кратным пяти», and the expected downtime from «несколько минут» to
  «несколько десятков секунд». (#149)

### Fixed

- **AWG keys hide IP on listing page** — `key_list_card` no longer shows the
  assigned IP for AmneziaWG keys (IP is meaningful in the config file, not as a
  display label); Xray keys are unaffected. (#145)
- **Deleted-key traffic preserved in dashboard totals** — `hard_delete_with_stats`
  previously removed both the key row and its `vpn_key_traffic_stats` entry,
  silently dropping lifetime bytes from the dashboard. A new
  `deleted_key_traffic_archive` table (schema version 22) captures the byte counts
  at deletion time within the same transaction; `traffic_totals()` and
  `top_users_by_traffic()` `UNION ALL` the archive so lifetime traffic is always
  reflected. (#146)
- **Deleted-key traffic archive consistency** — follow-up to #146: migration v22
  is now properly wired into the versioned ladder (`_migrate_v22`,
  `CURRENT_SCHEMA_VERSION = 22`); dashboard `avg_per_key_bytes` is now computed
  over the same live-plus-archive dataset as `total_bytes` so `avg × keys = total`;
  `top_users_by_traffic` username is deterministic (`MAX(username)`); covering
  indexes added on the archive table for index-only aggregation scans. (#147)
- **Dependency audit set realigned with the installed set** — `constraints.txt`
  (scanned by `pip-audit`) had drifted from `constraints-hashed.txt` (installed
  with `--require-hashes`): five transitive pins disagreed (`aiohappyeyeballs`,
  `certifi`, `idna`, `propcache`, `yarl`) and `cffi`/`pycparser` were missing
  entirely. `constraints.txt` is now generated as the un-hashed mirror of
  `constraints-hashed.txt` via `scripts/sync-constraints.py` (wired into
  `make update-hashes`), so the audited and installed sets can no longer diverge.
  (#141)
- **i18n key parity** — removed the orphan `btn_proxy_stats` key that existed only
  in the English catalogue, restoring ru/en parity; `i18n.t()` now falls back to
  the base (ru) string before the raw identifier when a key is missing in the
  active locale. Added `tests/test_i18n_parity.py` (key/placeholder/HTML parity)
  and `tests/test_env_settings_drift.py` (settings ↔ .env.example/README drift).
  (#141)
- **Documentation drift** — documented the WARP Telegram routing module and
  `WARP_PING_TARGET` in `README_RU.md` (previously English-only) and in
  `.env.example`; fixed the `BOT_LOCK_PATH` default and the `XRAY_FINGERPRINT`
  value list in `README.md`; refreshed the database-table list in both READMEs;
  surfaced previously undocumented tunables (`ANOMALY_*`, `KEY_EXPIRY_*`,
  `BOT_LANGUAGE`, staging dirs, …) in `.env.example`; aligned `CONTRIBUTING.md`
  with the actual CI gates. (#141)

### Security

- **WARP root-RCE via config hooks closed** — `awg-quick` executes
  `PreUp/PostUp/PreDown/PostDown` as root; both the bot-side
  `warp/config_validator.py` and the `vpnbot-warp-install` root boundary now
  reject any of these directives (case-insensitive). (#140)
- **AWG arbitrary root file-write and rollback corruption fixed** — `vpnbot-awg-apply`
  wrote the stripped config into the bot-writable staging directory via a plain
  `open("wb")`, allowing a symlink to redirect the write to any root-owned path;
  rollback aliased the canonical config, causing self-truncation. The helper now
  stages the strip-input in the root-owned canonical directory with
  `O_CREAT|O_EXCL|O_NOFOLLOW`. (#140)
- **Default-route guard extended** — `vpnbot-warp-routes` now skips any
  default-equivalent route (`default`, prefix length 0 or 1, including the
  two-`/1` split-default trick); `vpnbot-warp-install` validates every
  `AllowedIPs` token as a real CIDR at the root boundary. (#140)
- **Privileged-process zombie on timeout prevented** — `shell_runner.py` now
  launches subprocesses in a new session and sends `SIGKILL` to the entire process
  group on timeout, ensuring grandchild processes (e.g. `awg`) are also reaped;
  `xray_config._apply_helper` no longer retries on timeout to avoid a concurrent
  double-apply race. (#139)
- **Adapter injection vectors closed** — AWG config `label` field rejects
  whitespace/control characters; `dante_users` validates the password for `\n`,
  `\r`, `\x00`, and `:` at the adapter boundary (not only in the helper); the
  `email_label` field in `xray_config.add_client` is validated against
  `_EMAIL_SAFE_RE`. (#139)
- **Secrets no longer leak through ShellResult or logs** — `ShellResult.stderr` is
  now stored redacted; redaction happens before truncation so secrets cannot appear
  in the tail of a long error output. REALITY inbound API config (containing the
  private key) is written with `umask 0600` + `fsync` instead of to `/tmp`. (#139)
- **Staging symlink attacks prevented** — `privileged_helpers.py` enforces 0700 on
  an already-existing staging directory, forbids symlink staging roots, correctly
  removes symlinks on cleanup, and rejects `..` and symlinks in the helper path;
  `vpnbot-warp-install` rejects a symlinked source file and operates on `realpath`.
  (#139, #140)
- **Moderator-initiated block now revokes all backend access** — `block_user` was
  reachable by moderators but the wired revokers required superadmin, leaving every
  VPN key and proxy access active on the backend after a moderator block. The block
  flow now uses system revokers (`revoke_*_system`) with correct audit attribution.
  (#137)
- **`disable_protocol` no longer orphans live backend access** — it previously
  hard-deleted database rows without revoking the corresponding Xray client / AWG
  peer / Dante user / MTProto secret. It now revokes each key/access through the
  full delete pipeline, enforces superadmin, writes an audit record, and refuses to
  run if purge handlers are not wired. (#137)
- **Concurrent trial approval no longer double-issues keys** — `approve_trial_request`
  provisioned the key before atomically claiming the request, allowing two
  concurrent approvals to each create a key. A decision lock and fresh status
  re-check now guarantee exactly one provisioning. (#137)
- **Trial flow rejects blocked users** — `create_trial_request` and the trial
  request handlers now reject blocked users; `/start` no longer offers the trial
  button to blocked users. (#136, #137)
- **IDOR in key detail view fixed** — `open_key` now cross-checks the `owner` from
  callback data against the key's real owner, matching the behaviour of `revoke`
  and `delete`. (#136)
- **HTML truncation and escaping fixes** — `cap_telegram_html` now closes
  `i`/`u`/`s`/`blockquote` tags (not just `b`/`code`/`pre`) on truncation and
  drops a trailing half-cut HTML entity; the user note in the admin «edit note»
  prompt is now HTML-escaped (every other note render already escaped it). (#136)
- **`RateLimiter` eviction bypass fixed** — throttled entries are now kept
  most-recently-used so they cannot be evicted (which would reset the cooldown)
  under high churn. (#136)
- **Secrets excluded from `repr()` and tracebacks** — `Settings.bot_token` and
  `Settings.default_proxy_password` are marked `repr=False`; `VpnKey`, `ProxyAccess`,
  and `ProxyEntry` DTOs have redacting `__repr__` so `payload`/`password` fields
  do not appear in logs or tracebacks. (#135, #138)
- **Central log redaction** — a redaction formatter is applied to every log handler
  so secrets are masked in every record even if the call site omits `redact()`;
  log files remain `0600` after rotation via a secure `RotatingFileHandler`. (#135)
- **Config validation hardened** — control characters are now banned in network
  values (host/SNI/DNS/AllowedIPs/flow) to prevent injection into configs and
  links; Fernet key is validated to decode to exactly 32 bytes; non-positive
  `ADMIN_IDS` are rejected; empty `HEALTH_HOST` defaults to `127.0.0.1` instead of
  binding all interfaces. (#135)
- **DB file created mode 0600** — the database file is created with `0600`
  permissions before `aiosqlite` opens it, closing the world-readable window; WAL
  checkpoint (`TRUNCATE`) added to `close()` to limit WAL growth; FK enforcement
  after migration v16 fixed (raw connection + `commit()` before `finally`). (#138)
- **Dashboard timestamp timezone consistency** — dashboard cutoffs now use the same
  `+00:00` format as stored values, eliminating boundary skew in
  `keys_summary`/`count_new_users_since`/`count_announcements_since`; the audit
  prune and `count_audit_since` queries now use `idx_audit_log_created_at` again
  (the `REPLACE()` that prevented index use was removed). (#138)
- **CI action pinning** — `actions/checkout` and `actions/setup-python` are now
  pinned by commit SHA (with version comments) instead of mutable tags; `push`
  CI is scoped to `main`. (#141)
- **Lint suppressions scoped** — the project-wide `S608` (SQL injection) and
  `S603`/`S607`/`S404` (subprocess) ruff ignores are now scoped to the
  directories that legitimately need them (`db/`, `repositories/`, `deploy/`,
  `tests/`), so the rest of the tree is guarded against new violations. Added
  `*-wal`/`*-shm`/`*-journal` ignores and a vulnerability-response timeframe to
  `SECURITY.md`. (#141)
- **aiohttp advisories triaged (VEX)** — `pip-audit` now runs via `make audit`
  with a documented `--ignore-vuln` list for `CVE-2026-34993` and
  `CVE-2026-47265`. Both are fixed only in aiohttp 3.14.0, which the tree cannot
  adopt while `aiogram` (≤3.28.2) caps `aiohttp<3.14`, and neither applies to the
  bot's client-only, trusted-host usage. To be revisited when `aiogram` raises the
  cap. (#141)

## [1.2.0] — 2026-06-01

### Added

- **WARP Telegram routing module** — optional server-side AmneziaWG (`tg-warp`) tunnel that routes traffic defined by the uploaded config's `AllowedIPs` through a dedicated tunnel interface, with automatic health-based fallback to the direct path on tunnel loss. Disabled by default; managed from a new admin panel tab (📡 WARP-туннель) with config upload, enable/disable/restart, settings and delete. An asyncio health monitor pings the tunnel every 10 s, removing routes after 2 consecutive failures and restoring them after 3 consecutive successes. The bot stays unprivileged: all root actions go through new `vpnbot-warp-install` / `-iface` / `-routes` / `-status` sudo helpers. `AllowedIPs` is never modified; the server DNS resolver and default route are never touched. Adds the `warp_settings` table (schema version 20), the `warp/` package, `bot/handlers/admin_warp.py`, `bot/keyboards/warp_keyboard.py` and `scripts/vpnbot-warp-*`. (#118)
- **Protocol modules management** — new «⚙️ Модули протоколов» tab in the admin panel lets superadmins enable or disable any protocol (Xray, AWG, SOCKS5, MTProto) independently. Disabling a protocol requires two-step confirmation and hard-deletes all related keys and proxy entries from the database; the bot UI hides all buttons and menus for the disabled protocol. Re-enabling restores access in one click (historical data is not recovered). Server-side configs and Linux accounts are unaffected. Adds the `protocol_modules` table (schema version 21). (#125)
- **Usage rules on main menu** — the main menu screen now displays a usage rules block warning users that MAX messenger and torrent traffic through VPN are strictly prohibited. (#128)

### Changed

- **Admin panel proxy tab unified** — «Статус прокси» and «Статистика прокси» tabs merged into a single «🌐 Прокси: статус и статистика» tab. The new combined view shows service configuration, lifecycle counters, and the per-user table in one message; zero-value fields are hidden to reduce noise. (#124)
- **Admin panel button order and emojis** — admin panel buttons are now sorted from most to least frequently used and all labels carry emojis (📋 Заявки, 👥 Пользователи, 🔑 Выдать ключ, 🧪 Пробные доступы, 📊 Статистика ключей, 🌐 Прокси, 📢 Объявление, 📡 WARP-туннель, ⚙️ Модули протоколов, 🔍 Диагностика, 📜 Логи, 🔄 Восстановление, 💾 Бэкап). (#126)
- **WARP ping target configurable** — `PING_TARGET` default switched from `149.154.167.50` to `162.159.140.245` (Cloudflare anycast, reliably responds to ICMP and present in typical WARP `AllowedIPs`). Deployments with Telegram-only `AllowedIPs` can override via the new `WARP_PING_TARGET` env variable to prevent false health-monitor failures. (#130)
- **Health diagnostics severity** — running as root and `PRIVILEGE_HELPERS_ENABLED=false` are now reported as `warning` (⚠) instead of `failed` (✗); the overall backend diagnostics status no longer shows FAILED in these configurations. (#129)

### Fixed

- **WARP config delete removes files from disk** — `delete_config` now calls the new `vpnbot-warp-install remove` sub-command to delete `/etc/amnezia/tg-warp.conf` and `/etc/amnezia/tg-warp-routes.list`, preventing the PrivateKey from persisting after config deletion. A helper failure is propagated as `WarpError` so the database is kept intact if the removal fails. (#119)
- **WARP config install uses secure temp files** — `vpnbot-warp-install` now creates mode-600 temp files with `install -m 600 /dev/null` before writing any content, then atomically `mv`s them into place, eliminating the window where an intermediate file containing the PrivateKey could be world-readable. (#119)
- **WARP DB migration version counter** — `_apply_migrations` was missing the `version = 20` assignment after `_set_schema_version(20)`, breaking the consistent pattern used by every other migration block. (#119)
- **WARP routes skip default routes** — `vpnbot-warp-routes` now skips `0.0.0.0/0` and `::/0` entries from `AllowedIPs` with a warning to stderr, preventing accidental capture of the default route and host isolation. The `del` branch mirrors this symmetrically. (#120)
- **WARP cap_net_raw probe on startup** — `WarpManager._start_locked` now runs one test ping immediately after the interface comes up and logs a `WARNING` pointing the operator to `getcap $(which ping)` if it fails, before the health monitor starts its loop. (#120)
- **WARP upload size validated after download** — `warp_upload_receive` now checks `len(buffer.getvalue())` after `bot.download()` completes to enforce the 64 KB limit on actual downloaded bytes rather than relying solely on the client-reported `file_size`. (#120)
- **WARP CIDR validation** — `validate_amnezia_config` now validates each `AllowedIPs` token via `ipaddress.ip_network(strict=False)` and raises `WarpConfigError` for invalid CIDRs, preventing bogus route-count inflation. (#121)
- **WARP upload rate-limit** — `warp_upload_receive` now enforces the same per-user rate-limit as other WARP admin actions (30 s cooldown). (#121)
- **AWG client traffic NATted through tg-warp** — `vpnbot-warp-routes` now adds an `iptables -t nat POSTROUTING MASQUERADE` rule for traffic leaving via `tg-warp`, so AWG clients (source `10.0.0.x`) reach the WARP endpoint correctly. The rule is idempotent (`-C` check before `-A`) and removed symmetrically in the `del` branch. (#122)
- **FORWARD rules for awg0↔tg-warp** — `vpnbot-warp-routes` now manages two iptables `FORWARD` rules: allow `awg0→tg-warp` and allow `tg-warp→awg0 RELATED,ESTABLISHED`, ensuring bidirectional packet forwarding for VPN clients routed through the WARP tunnel. (#123)
- **WARP upload prompt deleted on success** — the upload prompt message is now saved to FSM state and deleted after a config is successfully installed, consistent with the behaviour in other bot input flows. Validation errors leave the prompt intact so the user can retry. (#127)
- **Anomaly dismiss i18n** — hardcoded `«✅ Я прочитал»` string in `services/anomaly_detection.py` replaced with the new `btn_anomaly_dismiss` i18n key (ru + en); dead `anomaly_dismiss_keyboard()` helper removed from `bot/keyboards/admin.py`. (#121)

### Security

- **WARP PrivateKey protection** — config install now writes exclusively through mode-600 temp files and config delete propagates helper errors rather than silently clearing the database, preventing PrivateKey material from being exposed in world-readable intermediate files or from persisting on disk after deletion. (#119)

## [1.1.0] — 2026-05-30

### Added

- **Xray TLS fingerprint selection** — a new step in the Xray key creation flow lets users (and admins) choose a TLS fingerprint right after the note prompt; the selected value is embedded in the VLESS link (`fp=`) and stored in the key payload. Ten fingerprints are supported: `firefox` (default), `chrome`, `safari`, `ios`, `android`, `edge`, `360`, `qq`, `random`, `randomized`. Legacy keys without a stored fingerprint transparently fall back to the global `XRAY_FINGERPRINT` env variable. (#115)
- **Per-key fingerprint editing** — the key detail card for active Xray keys now includes a «Изменить Fingerprint» button that opens an inline keyboard to change the fingerprint; the VLESS link is regenerated and the detail card updated immediately. (#115)
- **Anomaly alert dismiss button** — anomaly alert messages now include an inline «✅ Я прочитал» button; clicking it silently deletes the alert only from that admin's chat, leaving other admins' copies intact. (#116)

## [1.0.2] — 2026-05-28

### Fixed

- **AWG key detail** — removed IP and public key fields from the AmneziaWG key detail card; MTU is now displayed instead. Config hint after showing an AWG config updated from «AmneziaWG» to «AmneziaVPN» in both locales. (#106)
- **Offsite backup timer** — weekly backup timer no longer resets after a bot reboot. The last-backup timestamp is now persisted in `schema_meta`; on startup the loop sleeps only for the remaining interval, or sends immediately if 7+ days have elapsed. (#112)

### Changed

- **Prompt message cleanup** — the inline-keyboard prompt message shown when the bot awaits a text reply (note or custom MTU) is now deleted before the next message is sent, reducing chat clutter. Covers all key-creation and note-editing flows for both users and admins. (#107)
- **Python version declaration** — declared Python support narrowed to `>=3.12,<3.13` in `pyproject.toml` and updated in `README.md`, `README_RU.md`, `CONTRIBUTING.md` to reflect that only Python 3.12.x is tested and verified. (#111)
- **Docstrings** — added concise one-line docstrings to all public methods and functions across `services/`, `adapters/`, `repositories/`, `bot/handlers/`, `bot/keyboards/`, and `bot/middlewares/`. (#110)

## [1.0.1] — 2026-05-25

### Fixed

- **Xray API mode** — `xray api adu` / `xray api rmu` silently fail for VLESS in Xray 26.3.27 (exit 0, «Added 0 user(s)»). Replaced both with `_api_reload_inbound`: reads the target inbound from the on-disk config, then calls `rmi` + `adi` to atomically replace it in the running Xray process. `rmi` errors on first run (inbound not yet loaded) are logged at DEBUG and ignored; an exception is raised only when `adi` fails. Rollback in `_install_candidate_api` now also goes through `_api_reload_inbound` after restoring the backup, falling back to `systemctl reload/restart` only if `adi` itself fails. (#103)

### Changed

- **Protocol selection menu** — menu heading «Выберите тип ключа:» renamed to «Выберите протокол:» (ru/en); button labels updated: «Xray» → «Xray (VLESS+XReality)», «AWG» → «AmneziaWG 2.0» across all three keyboards. (#104)

## [1.0.0] — 2026-05-23

### Added

#### Core bot
- Telegram bot (aiogram 3) with user registration and access approval flow (pending → approved/blocked).
- Role-based access control: `SUPERADMIN`, `MODERATOR`, `APPROVED_USER`, `PENDING_USER`, `BLOCKED_USER`.
- `MODERATOR` role between `APPROVED_USER` and `SUPERADMIN`; moderators can approve/block pending users without full admin access.
- Bot UI language support via `BOT_LANGUAGE` (`ru` / `en`).
- Single-instance lock (`utils/single_instance.py`).
- Optional HTTP health endpoint (`adapters/health_server.py`, `HEALTH_HOST` / `HEALTH_PORT`).

#### Xray VLESS Reality
- Key creation, VLESS link + JSON config delivery, revocation, deletion.
- Startup reconciliation between SQLite and live Xray config.
- Traffic stats via Xray gRPC stats API (`XRAY_STATS_SERVER`).
- `XRAY_APPLY_MODE=api` — applies config changes through the Xray management API without restarting the service; incompatible with `PRIVILEGE_HELPERS_ENABLED=true` (validated at startup).
- `XRAY_MANAGE_SHORT_IDS` — optional automatic per-client short-ID management.

#### AmneziaWG
- Key creation, client config delivery (INI format), revocation, deletion.
- `amnezia://` deep-link alongside the INI config; MTU selectable during key creation.
- IPAM (automatic IP allocation within `AWG_NETWORK`), preshared key support.
- Startup reconciliation between SQLite, `awg0.conf`, and AWG runtime.
- Background traffic accounting: periodic transfer-counter sampling under the refresh lock.

#### Proxy backends
- **SOCKS5/Dante** — per-user Linux account management (create, lock, delete) via `vpnbot-socks5-user` sudo helper. `SOCKS5_LOGIN_PREFIX` enforcement prevents managing arbitrary system users.
- **MTProto** — `static` mode (shared secret) and `managed` mode (per-user secrets, atomic apply, backup/rollback via `vpnbot-mtproxy-apply` sudo helper). Output always includes plain and `dd` random-padding Telegram links.
- Proxy access lifecycle: issue, revoke, delete, per-user stats from SQLite.

#### Admin panel
- Pending request queue, user management (approve, block, view), key issuance per user.
- Audit log viewer with recursive secret masking; configurable retention via `AUDIT_RETENTION_DAYS`.
- Traffic stats (Xray via gRPC, AWG via background sampler).
- Backend diagnostics: per-backend `OK` / `DEGRADED` status with sanitised reason.
- Announcements to all approved users.
- Scheduled announcements: future delivery time set by admin; background scheduler dispatches at the configured moment.
- User notes: free-text memos attached to any user card, stored per-user.

#### Key lifecycle extras
- Key expiry notifications — `KEY_EXPIRY_NOTIFY_DAYS` controls how many days before expiry users are notified.
- Trial access — time-limited VPN keys for `PENDING_USER` and `BLOCKED_USER`; trial state tracked in DB with admin reset capability.
- User self-service key management — approved users can revoke or delete their own VPN keys without admin intervention.

#### Anomaly detection
- Background monitor flags keys with suspiciously high traffic or concurrent-connection patterns.
- Configurable window, IP threshold, cooldown, and optional auto-revoke (`ANOMALY_AUTO_REVOKE`).
- Flagged keys appear in the admin panel.

#### Off-site encrypted backups
- Periodic DB snapshots encrypted with `cryptography` (Fernet, `OFFSITE_BACKUP_ENCRYPTION_KEY`) and uploaded to a configured Telegram chat.

#### Storage
- SQLite via `aiosqlite` with schema bootstrap and migrations (`db/schema.sql`).
- Tables: `users`, `access_requests`, `vpn_keys`, `trial_key_requests`, `proxy_entries`, `proxy_accesses`, `audit_log`, `vpn_key_traffic_stats`.
- `SQLITE_SYNCHRONOUS` setting; configurable DB path via `DB_PATH`.

#### Deployment
- **Root + api mode** (default): `User=root`, `PRIVILEGE_HELPERS_ENABLED=false`, `XRAY_APPLY_MODE=api` — bot writes Xray config and applies changes directly via gRPC API; no sudo helpers required.
- **Non-root privilege-helper mode**: bot runs as `vpn-bot:vpn-bot`; root-only operations go through four fixed sudo helpers (`vpnbot-socks5-user`, `vpnbot-xray-apply`, `vpnbot-awg-apply`, `vpnbot-mtproxy-apply`) with restricted sudoers grants.
- `deploy/vpn-bot.service` — authoritative systemd unit; overwrites the system service file on every deploy.
- `deploy/check-nonroot-helper-mode.py` — preflight and postflight healthcheck with human-readable and JSON output, pre-start and post-start modes.
- `deploy/create-vpn-bot-user.sh` — helper to create the `vpn-bot` system account.
- Rotating file logs via `LOG_DIR`.
- Config backup with retention policy (`CONFIG_BACKUP_KEEP_LAST`).

#### CI and quality
- GitHub Actions: `dependency-audit` (pip_audit) → `tests` (ruff, compileall, mypy --strict, pytest ≥ 60 % coverage) on Python 3.12.
- Hashed constraints files (`constraints-hashed.txt`, `constraints-dev-hashed.txt`) installed with `--require-hashes` to guard against supply-chain tampering.
- Dependabot for pip and GitHub Actions.
- `CONTRIBUTING.md` — development setup, code quality gates, commit format, branch naming, security considerations, PR process.
- `CODE_OF_CONDUCT.md` — Contributor Covenant 2.1.
- `.github/ISSUE_TEMPLATE/` — bug report, feature request, security hardening templates; blank issues disabled.
- `.github/SECURITY.md` — security policy and responsible disclosure guide.

### Security
- Privilege separation: all root operations go through four fixed-path sudo entrypoints; bot process runs unprivileged in non-root mode.
- `SOCKS5_LOGIN_PREFIX` enforcement prevents the bot from managing arbitrary Linux users.
- Secret redaction in all audit records, error messages, and log output.
- Config writes are atomic: staged file → validate → swap, with backup and automatic rollback on apply failure.
- Managed MTProto secrets and env files are `root:root 0600`; backup directories are `root:root 0700`.
- `XRAY_APPLY_MODE=api` + `PRIVILEGE_HELPERS_ENABLED=true` combination rejected at startup.

[Unreleased]: https://github.com/Egor051/vpnbot/compare/v3.12.0...HEAD
[2.1.0]: https://github.com/Egor051/vpnbot/compare/v2.0.0...v2.1.0
[2.0.0]: https://github.com/Egor051/vpnbot/compare/v1.3.0...v2.0.0
[1.3.0]: https://github.com/Egor051/vpnbot/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/Egor051/vpnbot/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/Egor051/vpnbot/compare/v1.0.2...v1.1.0
[1.0.2]: https://github.com/Egor051/vpnbot/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/Egor051/vpnbot/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/Egor051/vpnbot/releases/tag/v1.0.0
