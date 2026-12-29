# A new release and the update of all servers

🇷🇺 Русская версия: [fleet-update.ru.md](fleet-update.ru.md)

«🧙 Мастер настройки → ⬆️ Обновить все серверы» updates the relays one after another and the main server last. One
confirmation, one TOTP code and one message for the whole run. The code: `services/fleet.py`,
`bot/handlers/admin_fleet.py`, `bot/fleet_views.py`.

## Which version

- **a relay** — the newest release, the tag `vX.Y.Z` ([which revision a relay deploys](relay.md#which-revision-a-relay-deploys));
- **the main server** — `origin/main`. When the branch is ahead of the release the plan says so: «Основной сервер получит
  ещё N commit после релиза vX.Y.Z», and its target reads `v3.8.0+4`.

A server that is there already has ✅ in the plan and is left out.

## The plan

«⬆️ Обновить все», or «Выбрать серверы» → «📋 План для выбранных». For every server: now → then, and its place in the
order. The plan promises no time: that depends on whether GitHub confirms the tests of this version, and earlier updates
do not tell. How long an update did take stands beside every finished server in the run's message:
«✅ he2: v3.10.0 — 1 мин».

The tests of the new version have passed in CI on GitHub, and a server does not repeat them
([deployment.md](deployment.md#cis-verdict-instead-of-the-suite)). When GitHub does not answer, the server runs them
itself: more than 40 minutes on 1 vCPU, and the run drags on. When CI still runs for the version, the update of the very
first server stops and changes nothing: repeat it when CI is over. The VPN works meanwhile, but
for the short restart of the services at the end of each server's update.

When a new release comes out while the plan is being read, nothing starts: the bot asks to open the plan again. When
it comes out during the run, the run stops before the next relay: a relay takes the newest release there is, and that
one was not confirmed. The same goes for new commits in `main`: all of the main server's update is made of them, and a
relay's update begins with `redeploy.sh` of `main`. And for the release's tag when it is moved to other code or
deleted: the bot keeps what the tag pointed at when you confirmed. The list of tags is compared too: a relay takes the
newest tag even when it has no release, so an extra tag lets no run start and stops one that runs. The main server
does not depend on tags. The run stops before the next server and asks for a new plan. When GitHub does not confirm
the plan's code at the press of the button, the run does not start: there would be nothing to compare with later. When
GitHub falls silent during the run, the run goes on. The check comes right before each server's start; on the main
server that is after the wait for a busy wizard. The server fetches the code from GitHub by itself a few seconds
later, and that pause is not covered.

## The order

That of [the OS packages](packages.md#the-order-of-the-servers): a relay abroad through which nobody goes first, then the
others, last of the relays the one that carries the others' traffic. The main server after them all.

## The run

- **A relay** is updated as by «⬆️ Обновить агент» on its page. A dropped SSH session
  [is no failure](relay.md#when-the-connection-drops-during-an-update). When an update or a rollback runs there already, the
  bot waits for its end. Only the version of the plan counts as done: after a rollback the run stops, and «🔁 Повторить»
  updates that relay.
- **After each relay** the bot checks that traffic passes through it, 6 times over 3 minutes. When it passed before the
  update and no longer does, the run stops.
- **The main server** is updated by the wizard's usual mode ([wizard.md](wizard.md#️-обновить-бота)); its checks come at the
  very end. When the server differs from the repository the wizard sends a message of its own,
  [«⚠️ Что разошлось»](drift.md). Once the update goes through from there, the run finishes by itself.
- **A restart of the bot** does not break the run, the one in the main server's step included: the bot goes on in the same
  message. The state is in `schema_meta` `fleet_run`. The main server is updated in the middle of the run, so the new
  version goes on with what the previous one wrote: the estimate (`minutes`) that v3.10.0 and older kept is left out. A
  relay that was being updated then is not started again: the bot waits for how it ends. When its update had not begun
  yet, the bot first looks again whether the code is still the one you confirmed.
- **«⏸ Остановить после текущего»** — the next server does not start until «▶️ Продолжить».

Opened from the menu again, the run and its result move to that message.

## A failure

The run stops, the other servers are untouched. The buttons:

| Button | What it does |
|---|---|
| «🔁 Повторить» | updates this server again and goes on |
| «⏭ Пропустить этот» | leaves it on its previous version and goes on |
| «📄 Лог» | the log of this relay's update |
| «✖️ Закончить» | finishes the run |

The confirmation holds for a day. After that «🔁 Повторить» and «▶️ Продолжить» finish the run: a new plan and a new code
are needed.

## What is refused

- A run does not start while another one, the wizard or an upgrade of OS packages on a relay is at work. A stopped run does
  not go on while OS packages are being upgraded, on a relay or on the main server, nor while the wizard is busy otherwise.
- The button confirms the servers, the release and the code (`main` and the tag) its plan showed: when any of it has changed
  since, nothing starts and the bot asks to open the plan again.
- What an update that went well warns of (no personal SSH key, tests without a memory limit) is under the list of servers.
- While the servers are being updated no OS packages are installed, neither by a button nor by themselves. While the run
  is stopped and waits for you, they may be.

## The notice of a new release

Every 6 hours the bot reads the list of releases on GitHub (no token, `adapters/bot_releases.py`). One message per version,
and only when some server is behind: the number, the beginning of the release notes, the servers, and «⬆️ Обновить все»,
«Выбрать серверы», «📄 Всё о релизе», «Не сейчас». Drafts and prereleases are left out. When GitHub does not answer the
bot tries again in 6 hours and says nothing.

The notice is on by default and is switched off on the same screen: «🔔 Сообщать о новых релизах». The bot never updates a
server by itself.

## Security

- Superadmins only. The confirmation is the dangerous action `fleet_update` ([TOTP](wizard.md#totp)).
- The buttons of a run ask for no code: they act on the run that was confirmed with one, and for a day only.
- The audit has `fleet_update_started`, `fleet_update_stopped`, `fleet_update_resumed`, `fleet_update_finished`,
  `fleet_update_ended`, `fleet_notice_changed`, and for every server the rows of its own update.
