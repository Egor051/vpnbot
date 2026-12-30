# Прокси-бэкенды (SOCKS5 / MTProto)

Бот не устанавливает Dante или MTProxy. Подготовьте их на VDS заранее, затем включите
соответствующие флаги в окружении (см. [Конфигурация](configuration.ru.md)).

## SOCKS5 / Dante

- Dante слушает на настроенном публичном host/порту, например `0.0.0.0:31337`.
- Аутентификация — через логин/пароль системного Linux-пользователя.
- В production процесс бота не вызывает инструменты управления аккаунтами напрямую. Он использует `sudo -n /usr/local/sbin/vpn-bot-socks5-user ...`; только хелпер имеет право вызывать `getent`, `useradd`, `chpasswd`, `passwd -l` и `userdel`.
- Бот отказывается управлять Linux-пользователями, логин которых не начинается с `SOCKS5_LOGIN_PREFIX`.
- **Конфиг демона — ваш, кроме одного блока.** В `/etc/danted.conf` деплой ведёт только правила
  между двумя маркерами ([закрытые сети](#закрытые-сети)). Остальное правите вы: порт листенера,
  `external:`, свои правила. Форма файла с плейсхолдерами — `deploy/danted.conf.example`; из него
  же пишет файл [установка протокола из бота](protocol-install.ru.md). Если настраиваете сами,
  заполните плейсхолдеры в копии; делать `cp` **нельзя**. `socksmethod: username` не меняйте: на нём
  держатся пользователи, которых создаёт бот. Порт в `internal:`
  обязан совпадать с `SOCKS5_PORT` из `.env`, а `external:` — это переключатель WARP proxy egress,
  см. [WARP → WARP proxy egress](warp.ru.md#warp-proxy-egress-маскировка-исходящего-ip-прокси) и
  `deploy/danted-warp.conf` перед изменением.

### Закрытые сети

Клиент SOCKS5 выходит в интернет, но не попадает на сам сервер и в частные сети за ним. Это правила
`socks block` между маркерами `# >>> vpn-bot: closed networks` и `# <<< vpn-bot: closed networks`:
по одному на каждую сеть IPv4 из [общего списка](hysteria.ru.md#закрытые-сети-acl).

- **Кто ведёт.** Деплой: он берёт блок из `deploy/danted.conf.example`, проверяет результат через
  `danted -V` и перезапускает danted, если тот работал. Руками ничего делать не нужно. Правки между
  маркерами следующий деплой заменит.
- **Место.** В файл без маркеров деплой вставляет блок перед первым `socks pass`. Потом место не меняет:
  выше может стоять ваше правило. Danted выполняет первое совпавшее правило, поэтому **блок, который
  перенесли ниже общего `socks pass`, ничего не закрывает**. Деплой этого не заметит.
- **Если блок не встал.** Так бывает, когда в файле нет `socks pass`, маркеры испорчены или `danted -V` не
  принял файл. Чаще всего причина в том, что адреса `external:` сейчас нет на сервере: не поднят туннель
  WARP. Деплой пишет предупреждение с причиной, не трогает файл и danted и идёт дальше. Следующий деплой
  поставит блок сам, до него об отличии напоминает ежедневная [проверка хоста](host-state.ru.md).
- **`command:` в правилах обязателен.** Без него правило ловит и ответы клиенту, у которого свой адрес
  частный: у такого клиента перестаёт работать UDP.
- **Публичный адрес сервера правила не закрывают** — почему и что с этим делать,
  [hysteria.ru.md](hysteria.ru.md#закрытые-сети-acl).

## Через внутренний relay

Если есть внутренний relay (в РФ), SOCKS5 можно выдавать через него **всегда**, а не только пока
main отрезан: «🛰 Relay» → «🛡 Отказоустойчивость» → «⚙️ Дополнительно» → «🧦 SOCKS5 через relay» (по умолчанию выключено,
[failover.ru.md](failover.ru.md)).

- **Адрес** в ссылках — DNS-имя (`px.<зона>`), а не IP. Умер или сменился relay — бот переводит имя,
  ссылки остаются прежними.
- **Порядок.** Порт добавляется на внешние relay и на внутренний, relay достаёт до него, запись DNS
  создаётся и видна публичным резолверам — и только потом меняются ссылки. Любой провал оставляет их
  как были.
- **Рассылка.** Одно сообщение с новой ссылкой — только после «📣 Разослать пользователям с прокси новую ссылку».
- **Выключили** — ссылки снова с `SOCKS5_HOST`, а имя указывает на главный сервер, поэтому выданные
  ссылки продолжают работать.
- MTProto через relay не выдаётся.

## Пока main отрезан от РФ

Адрес main в это время мёртв на границе, и прокси, выданный как `SOCKS5_HOST:SOCKS5_PORT`, у пользователей из
РФ не работает. Когда DNS-имена стоят на [запасном сервере](failover.ru.md#запасной-сервер):

- **Адрес.** Раздел «Прокси» и всё, что бот выдаёт для SOCKS5 и MTProto (`Host`/`Port`, `socks5://`,
  `https://t.me/socks?…`, `https://t.me/proxy?…`, статистика), рендерится с **IPv4 запасного**, порт прежний;
  имена вернулись на main — снова `SOCKS5_HOST` / `MTPROTO_HOST`. Один источник —
  `ProxyEndpoints.endpoint()` в services/proxy_endpoint.py. Логины, пароли и секреты те же. Подробно —
  [failover.ru.md → Адрес прокси](failover.ru.md#адрес-прокси).
- **Проброс.** Пока отказоустойчивость включена, каждый relay за рубежом постоянно пробрасывает `SOCKS5_PORT` (и
  `MTPROTO_PORT`, если модуль включён) как необязательный порт: остановленный danted там предупреждение, а не
  мёртвый relay. Бот поддерживает это сам. **Не** выключайте и не включайте модуль SOCKS5, чтобы «пнуть»
  проброс: это удаляет все SOCKS5-доступы.
- **Карточка.** SOCKS5-карточка заканчивается кликабельной ссылкой «➕ Добавить прокси в Telegram»
  (`https://t.me/socks?…`), а не строкой «Telegram:», которую принимали за отдельный ключ. Когда
  MTProto выключен, ничего о нём нет ни в «Прокси», ни в рассылке.
- **Только TCP CONNECT.** UDP ASSOCIATE через relay не работает (danted отдаёт для UDP свой адрес);
  Telegram хватает TCP.
- **danted** видит все такие подключения с IP relay: `client pass` / `socks pass` должны пускать его
  (в шаблоне `from: 0.0.0.0/0`); свой fail2ban на danted — relay в `ignoreip`.
- **Сохранённые ссылки** сами не переедут: после переключения — по желанию — «📣 Разослать
  пользователям с прокси новую ссылку» на экране DNS-имён.

## MTProto static mode

- Установите `MTPROTO_MODE=static` и задайте `MTPROTO_SECRET`.
- MTProxy управляется вне бота через собственный systemd unit.
- В static-режиме бот не редактирует файлы MTProxy.
- Вывод для пользователя всегда содержит обе Telegram-ссылки: сначала обычный секрет, затем вариант с random padding `dd`.
- Static-режим использует общий секрет; блокировка одного пользователя деактивирует только запись в боте и не отзывает доступ на уровне сервера.

## MTProto managed mode

- Установите `MTPROTO_MODE=managed`; не задавайте общий production-секрет в `MTPROTO_SECRET` для новых пользователей.
- MTProxy должен быть уже установлен и иметь рабочие файлы `proxy-secret` и `proxy-multi.conf`.
- Установите managed wrapper/drop-in один раз при деплое. Модель по умолчанию — **root-wrapper**:
  wrapper запускается от root. systemd запускает wrapper под root, wrapper читает managed
  env/секреты, доступные только root, и запускает `mtproto-proxy` с `-u mtproxy` из
  `MTPROTO_RUN_USER`, чтобы процесс прокси сбрасывал привилегии изнутри. Порт прокси занимает от
  root до сброса привилегий, поэтому для порта ниже 1024 дополнительные capabilities не нужны.
  Пользователь никогда не root: при пустом `MTPROTO_RUN_USER`, `root` или любом аккаунте с uid 0 и
  бот (settings, с WARNING), и обёртка (с предупреждением в журнале) берут выделенного системного
  пользователя `mtproxy`, а если его нет или у него uid 0, обёртка не запускает прокси.
  `scripts/deploy.sh` создаёт `mtproxy` (`useradd --system`) там, где MTProxy включён, а
  пользователя нет; Phase 1 печатает, под каким пользователем будет работать прокси.
  ```bash
  # /opt/vpn-service/scripts — собственный каталог scripts/ checkout'а (владелец root):
  # wrapper кладётся в него, сам каталог с другим режимом не пересоздаётся.
  sudo install -m 700 -o root -g root deploy/run-mtproxy-managed /opt/vpn-service/scripts/run-mtproxy-managed
  sudo install -m 700 -d /etc/systemd/system/mtproxy.service.d
  sudo install -m 600 deploy/mtproxy-vpn-bot-managed.conf /etc/systemd/system/mtproxy.service.d/vpn-bot-managed.conf
  sudo install -m 700 -d /etc/mtproxy/vpn-bot /etc/mtproxy/vpn-bot/backups
  sudo chown root:root /etc/mtproxy/vpn-bot /etc/mtproxy/vpn-bot/backups
  sudo /opt/vpn-service/.venv/bin/python - <<'PY'
  import json, secrets
  from pathlib import Path
  managed = Path("/etc/mtproxy/vpn-bot")
  placeholder = secrets.token_hex(16)
  (managed / "managed-secrets.json").write_text(json.dumps({
      "version": 1,
      "generation": 0,
      "managed_by": "vpn-bot",
      "secrets": [],
      "runtime_secrets": [{"secret": placeholder, "fingerprint": "empty-placeholder", "purpose": "empty-placeholder"}],
  }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
  (managed / "mtproxy.env").write_text(
      "MTPROTO_BINARY_PATH=/usr/local/bin/mtproto-proxy\n"
      "MTPROTO_RUN_USER=mtproxy\n"
      "MTPROTO_RUN_GROUP=mtproxy\n"
      "MTPROTO_PROXY_SECRET_PATH=/etc/mtproxy/proxy-secret\n"
      "MTPROTO_PROXY_MULTI_CONF_PATH=/etc/mtproxy/proxy-multi.conf\n"
      "MTPROTO_MANAGED_SECRETS_PATH=/etc/mtproxy/vpn-bot/managed-secrets.json\n"
      "MTPROTO_PORT=8443\n"
      "MTPROTO_INTERNAL_STATS_PORT=8888\n"
      "MTPROTO_WORKERS=1\n",
      encoding="utf-8",
  )
  PY
  sudo chmod 600 /etc/mtproxy/vpn-bot/managed-secrets.json /etc/mtproxy/vpn-bot/mtproxy.env
  sudo chown root:root /etc/mtproxy/vpn-bot/managed-secrets.json /etc/mtproxy/vpn-bot/mtproxy.env
  sudo systemctl daemon-reload
  sudo systemctl restart mtproxy
  sudo systemctl status mtproxy --no-pager
  sudo ss -tlnp | grep 8443
  ```
  Этот фрагмент — root-модель: бот сам работает от root и читает файлы, доступные только root.
  С non-root ботом и `PRIVILEGE_HELPERS_ENABLED=true` бот должен читать `managed-secrets.json` и
  `mtproxy.env`, поэтому запустите `deploy/setup-nonroot-helper-mode.sh` **после** фрагмента (или
  повторно): он выставляет `/etc/mtproxy/vpn-bot` в root:vpn-bot `0750`, а оба файла — в
  root:vpn-bot `0640`, те же режимы, что пишет сам apply-хелпер. Повторный запуск фрагмента после
  этого снова делает их доступными только root, и выдача/отзыв в боте перестанут работать.
- Drop-in очищает любые существующие `User=`/`Group=` из `mtproxy.service`; вывод `systemctl show mtproxy -p User -p Group -p ExecStart` должен показывать пустые `User`/`Group` и `ExecStart=/opt/vpn-service/scripts/run-mtproxy-managed`.
- Если `MTPROTO_MANAGED_WRAPPER_PATH` или `MTPROTO_MANAGED_ENV_PATH` отличаются от дефолтов, отредактируйте установленный wrapper/drop-in при деплое и вручную выполните `systemctl daemon-reload`.
- Установленный wrapper — это копия `deploy/run-mtproxy-managed` (не симлинк; gitignore-артефакт установки, поэтому `git pull`/`git reset` его не трогают). Актуальным его держит `scripts/deploy.sh`: это запись `OUT_OF_REPO_HELPERS` (`absent-ok`, режим `0700`), так что, когда managed mode на хосте настроен, каждый деплой, меняющий `deploy/run-mtproxy-managed`, атомарно ставит его, перезапускает `mtproxy`, если тот работал (неудачный рестарт откатывает деплой), а при откате возвращает старую копию. Хост без managed mode ничего не получает.
- Перед включением `MTPROTO_MODE=managed` убедитесь, что `MTPROTO_MANAGED_SECRETS_PATH` в живом `mtproxy.env` указывает на каталог, где реально лежит `managed-secrets.json`. Managed-каталог — `/etc/mtproxy/vpn-bot/` (с дефисом — как репо-дефолт и `MTPROTO_MANAGED_ENV_PATH`); устаревший путь без дефиса вроде `/etc/mtproxy/vpnbot/managed-secrets.json` не будет найден, и wrapper не сможет прочитать секреты. Сначала согласуйте написание и в переменной окружения, и в пути файла на диске.
- Не устанавливайте `MTPROTO_MODE=managed` в `vpn-bot`, пока baseline-конфигурация выше не перезапустится успешно и `mtproxy` не будет активен/слушает порт. Issue/revoke откажут, если `MTPROTO_MANAGED_SECRETS_PATH` или `MTPROTO_MANAGED_ENV_PATH` отсутствуют, поэтому первый apply хелпера всегда имеет known-good файлы для rollback.
- Во время работы бот размещает MTProxy-кандидаты в `/run/vpn-bot/mtproxy`. Хелпер `/usr/local/sbin/vpn-bot-mtproxy-apply` валидирует эти файлы, записывает `managed-secrets.json` и `mtproxy.env`, перезапускает `mtproxy`, проверяет `systemctl is-active`, проверяет, что `MTPROTO_PORT` слушает, и восстанавливает предыдущие managed-файлы при ошибке apply.
- Цели хелпера зафиксированы в нём самом, а не берутся из настроек бота: файлы в `/etc/mtproxy/vpn-bot/` и unit `mtproxy`. В режиме хелперов оставьте `MTPROTO_MANAGED_SECRETS_PATH` и `MTPROTO_MANAGED_ENV_PATH` по умолчанию, в `/etc/mtproxy/vpn-bot/`, а сервис — с именем `mtproxy`.
- Бэкапы зависят от режима. Бот под root (без хелперов) копирует managed-файлы в `MTPROTO_BACKUP_DIR/<backup-id>/` (по умолчанию `/etc/mtproxy/vpn-bot/backups`) и хранит последние `MTPROTO_KEEP_LAST_BACKUPS`. Хелпер пишет `<name>.<time_ns>.bak` рядом с каждым файлом в `/etc/mtproxy/vpn-bot/` (например, `managed-secrets.json.1764000000000000000.bak`) и хранит 10 самых новых для каждого файла; `MTPROTO_BACKUP_DIR` он не использует.
- Обычные issue/revoke не пишут в `/etc/systemd/system` и не запускают `systemctl daemon-reload`; устанавливайте/обновляйте MTProxy unit/drop-in вручную при деплое.
- Managed mode обеспечивает реальный per-user revoke: удаляется только секрет конкретного пользователя из active MTProxy list. Секреты других остаются в managed-файле.
- Сырые MTProto-секреты не отображаются в статусе администратора, audit log, логах, README или `.env.example`; диагностика использует только счётчики и fingerprint'ы.
- Root-модель: managed secrets и env-файлы — root:root `0600`; директории backup — root:root `0700`; файлы backup с секретами — root:root `0600`. Режим хелперов: managed-каталог — root:vpn-bot `0750`, managed-файлы и `.bak`-копии хелпера (в них те же секреты) — root:vpn-bot `0640`. В обоих режимах: wrapper — root:root `0700`; systemd drop-in без секретов, может быть root:root `0600`.

### Проверки видимости секретов в managed mode

- `systemctl cat mtproxy` и `systemctl show mtproxy -p User -p Group -p ExecStart -p Environment` должны показывать только пути к wrapper/env, но не сырые секреты. В дефолтной root-wrapper модели `User` и `Group` пусты на уровне сервиса.
- `journalctl -u vpn-bot` и `journalctl -u mtproxy` не должны содержать сырых MTProto-секретов; бот маскирует данные audit/ошибок, а wrapper не выводит секреты. Если ваша сборка MTProxy логирует принятые секреты или сгенерированные ссылки, не используйте managed mode, пока логирование не отключено или бинарник не заменён.
- Официальный бинарник `mtproto-proxy` принимает клиентские секреты как аргументы `-S <secret>`. Это значит, что сырые секреты могут быть видны в argv процесса для root и для непривилегированных пользователей, если `/proc` не защищён. Ограничьте shell-доступ, смонтируйте `/proc` с `hidepid=2` (`scripts/vpn-bot-host-check` показывает строку `WARN proc hidepid`, пока MTProto включён, а у `/proc` его нет) и не включайте managed mode с этим бинарником, если требование — «сырые MTProto-секреты никогда не видны при инспекции процессов на уровне root».

### Ручной rollback для managed MTProto

1. Остановите `vpn-bot`.
2. Найдите последний known-good backup: в root-модели — в `MTPROTO_BACKUP_DIR`, по умолчанию `/etc/mtproxy/vpn-bot/backups`; в режиме хелперов — файлы `<name>.<time_ns>.bak` в `/etc/mtproxy/vpn-bot/` (самый новый — с наибольшим числом).
3. Восстановите из него предыдущие managed secrets/env-файлы, если автоматический rollback не сработал, сохранив владельца и режим заменяемого файла (в режиме хелперов — `sudo install -m 640 -o root -g vpn-bot <backup> <target>`).
4. Выполните `sudo systemctl restart mtproxy`.
5. Проверьте `sudo systemctl status mtproxy --no-pager` и `sudo ss -tlnp | grep 8443`.

## Статистика прокси

Статистика прокси — это lifecycle/accounting-статистика из SQLite: выдано, активно,
отозвано/деактивировано, временные метки, статус, причина, ошибка. Бот не придумывает per-user
трафик для Dante или MTProxy. Без per-login accounting в Dante или надёжного агрегированного
stats endpoint для MTProxy трафик отображается как недоступный.
