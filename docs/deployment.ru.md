# Развёртывание

Поставляемый systemd-юнит ожидает проект в `/opt/vpn-service`. Если развёртываете в другое
место, обновите `deploy/vpn-bot.service` перед установкой.

Есть две модели развёртывания:

- **Root-развёртывание (текущий дефолт — `XRAY_APPLY_MODE=api`, `User=root`).** Ключи меняются в работающем Xray через его gRPC API, и [соединения других людей не рвутся](#открытые-соединения-при-изменении-ключа); sudo-хелперы не нужны. Под это уже настроен поставляемый `deploy/vpn-bot.service`.
- **Non-root развёртывание (privilege-helper mode, `User=vpn-bot`).** Усиленная модель: каждое привилегированное изменение бэкенда идёт через фиксированные sudo-хелперы. Включается правкой юнита и `PRIVILEGE_HELPERS_ENABLED=true`.

> ⚠️ **`deploy/vpn-bot.service` — авторитетный источник.**
> Каждый деплой копирует его дословно в `/etc/systemd/system/vpn-bot.service`. Ручные правки
> системного файла перезаписываются при следующем деплое. Текущий файл запускает бота как
> `User=root` с `ProtectSystem=false` для `XRAY_APPLY_MODE=api`. При смене модели сначала
> обновите `deploy/vpn-bot.service` — не редактируйте системный файл напрямую.

## Xray API Mode

> ⚠️ **`XRAY_APPLY_MODE=api` требует root и несовместим с privilege helpers.**
> Это **единственная каноническая формулировка** правила api/root; остальные доки ссылаются сюда.
> - `XRAY_APPLY_MODE=api` — **единственный** режим, позволяющий добавлять/удалять ключи Xray без перезапуска сервиса. Без него каждое создание/удаление ключа вызывает полный перезапуск Xray, обрывая все активные подключения.
> - `XRAY_APPLY_MODE=api` **несовместим** с `PRIVILEGE_HELPERS_ENABLED=true` — бот откажет в запуске, если заданы оба.
> - Для api-режима бот **должен запускаться под root** (`User=root` в service-файле) с `PRIVILEGE_HELPERS_ENABLED=false`.
> - В non-root privilege-helper модели используйте `XRAY_APPLY_MODE=restart` (или `reload`); helper игнорирует `api`/`reload` и всегда перезапускает Xray.

Для усиленного production-развёртывания предпочтительна non-root privilege-helper модель: она
оставляет бота непривилегированным ценой короткого рестарта Xray при каждом изменении ключа.

### Открытые соединения при изменении ключа

В api-режиме выдача и отзыв ключа меняют пользователей работающего inbound (`xray api adu` и
`rmu`), сам inbound остаётся. **Соединения других людей не рвутся** (проверено на Xray от
25.10.15 до 26.12.22). Отозванный ключ с этого момента не открывает новых соединений; уже
открытое живёт, пока его не закроет приложение, а на Xray 26.12.22 обрывается сразу.

Inbound по-прежнему пересобирается (`xray api rmi` + `adi`) в двух случаях:

- **У ключа свой shortId** (`XRAY_MANAGE_SHORT_IDS=true`, по умолчанию выключено). Список shortId
  у работающего inbound через API не меняется. Ключ, выданный при включённом параметре, свой
  shortId сохраняет, поэтому и его отзыв — пересборка.
- **Xray не подтвердил изменение**, например `config.json` правили руками и не перезапустили
  Xray, или у клиента в нём нет метки (`email`). В логе будет `rebuilding the inbound` и причина.

До Xray 26.11.9 включительно открытые соединения переживают пересборку. **На Xray 26.12.22 она
обрывает открытые соединения всех, кто на этом inbound**, в том числе у ключей XHTTP: они входят
через `vless-in`. Приложения переподключаются сами, но звонок или скачивание рвётся. Поэтому на
этой версии оставьте `XRAY_MANAGE_SHORT_IDS=false`, если параметр вам не нужен.

Одно изменение перезапускает Xray целиком и рвёт соединения всех на любой версии: первый ключ,
выданный или отозванный после смены `WARP_PROXY_EGRESS_ENABLED` или адреса WARP-туннеля
([warp.ru.md](warp.ru.md)).

### Переменные `.env` для api-режима

```dotenv
XRAY_APPLY_MODE=api
XRAY_INBOUND_TAG=vless-in          # должен совпадать с полем "tag" VLESS inbound в config.json
XRAY_STATS_SERVER=127.0.0.1:10085  # должен совпадать с портом API inbound dokodemo-door
```

Также установите `PRIVILEGE_HELPERS_ENABLED=false` (или не указывайте) при использовании
api-режима.

### Разовая подготовка сервера

Перед запуском бота в api-режиме настройте Xray API inbound и задайте тег VLESS inbound в
`/usr/local/etc/xray/config.json`:

> На **чистом хосте** начинайте с `deploy/xray/config.skeleton.json` — это трекнутая форма
> этого файла: всё описанное ниже в ней уже есть, а на месте секретов стоят плейсхолдеры.
> Деплой её не устанавливает (бот перезаписывает `config.json` в рантайме, поэтому
> копировать поверх нельзя) — шаги bootstrap и read-only проверку расхождений, которую
> Phase 1 гоняет против этого скелета на каждом деплое, см. в
> [backend-config-sync.ru.md](backend-config-sync.ru.md#bootstrap-на-чистом-или-переехавшем-хосте).

1. Добавьте `"tag": "vless-in"` к объекту VLESS inbound (тег должен совпадать с `XRAY_INBOUND_TAG`):

```json
{
  "inbounds": [
    {
      "tag": "vless-in",
      "port": 443,
      "protocol": "vless",
      "...": "..."
    }
  ]
}
```

2. Убедитесь, что блок Xray API и `dokodemo-door` API inbound присутствуют в `config.json`.
   Порт должен совпадать с `XRAY_STATS_SERVER`:

```json
{
  "api": {
    "tag": "api",
    "services": ["HandlerService", "StatsService", "LoggerService"]
  },
  "inbounds": [
    {
      "tag": "api-in",
      "listen": "127.0.0.1",
      "port": 10085,
      "protocol": "dokodemo-door",
      "settings": { "address": "127.0.0.1" }
    }
  ],
  "routing": {
    "rules": [
      { "inboundTag": ["api-in"], "outboundTag": "api", "type": "field" }
    ]
  }
}
```

3. Перезапустите Xray один раз, чтобы тег вступил в силу, и проверьте конфигурацию:

```bash
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo systemctl restart xray
sudo systemctl status xray --no-pager
```

> **Prerequisite, который вы не устанавливали и который этот репозиторий не трекает: drop-in на
> одиночный конфиг.** Всё описанное выше — и весь путь применения конфига Xray ботом — исходит из
> того, что демон грузит *один файл*, `XRAY_CONFIG_PATH` (дефолт `/usr/local/etc/xray/config.json`).
> Это **не** дефолт upstream-Xray: штатный юнит запускается с `xray run -confdir …`, то есть
> сливает каталог. Привязку к одиночному файлу делает systemd-drop-in, который пишет upstream'овский
> `install-release.sh`:
>
> ```bash
> # проверка только на чтение — ожидаем: ExecStart= (пустой, сброс), затем `xray run -config <path>`
> systemctl cat xray | sed -n '/donot_touch/,$p'
> ls -l /etc/systemd/system/xray.service.d/
> ```
>
> Если этот drop-in отсутствует или заменён вариантом с `-confdir`, бот продолжит корректно
> перезаписывать `config.json`, а демон продолжит его игнорировать — отзывы будут выглядеть
> успешными и ничего не менять. Файл **намеренно не трекается здесь**: им владеет
> upstream-установщик, который называет его `10-donot_touch_single_conf.conf` и прямо внутри
> предупреждает, что любые ваши правки в нём теряются на следующем обновлении Xray. Проверяйте
> его, а не вендорите.

4. Установите service-файл и запустите бота:

```bash
sudo cp deploy/vpn-bot.service /etc/systemd/system/vpn-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now vpn-bot
sudo systemctl status vpn-bot
```

`deploy/vpn-bot.service` уже содержит `User=root`, `ProtectSystem=false` и не имеет
ограничений `ReadWritePaths` — ручные правки service-файла не нужны.

## Root-развёртывание (api mode, `User=root`)

Файл сервиса в репозитории уже настроен для root+api mode. См. [Xray API Mode](#xray-api-mode)
выше для необходимых переменных `.env` и разовой подготовки конфигурации Xray. Создавать
системного пользователя `vpn-bot` или устанавливать sudo-хелперы для этой модели не нужно.

## Non-root развёртывание (privilege-helper mode, `User=vpn-bot`)

Обновите `deploy/vpn-bot.service`, установив `User=vpn-bot`, `Group=vpn-bot`,
`ProtectSystem=strict` и восстановив `ReadWritePaths` перед деплоем. Затем:

1. Держите `/opt/vpn-service`, файлы деплоя, `.env` и `.venv` под владением root/оператора, недоступными для записи от `vpn-bot`.
2. Создайте системную учётную запись `vpn-bot:vpn-bot`.
3. Дайте `vpn-bot` право на запись только в runtime-состояние: `/opt/vpn-service/data`, `/opt/vpn-service/logs` (если включены файловые логи) и `/run/vpn-bot`, создаваемый systemd.
4. Установите фиксированные хелперы в `/usr/local/sbin` и `/etc/sudoers.d/vpn-bot` только с этими точками входа.
5. Включите `PRIVILEGE_HELPERS_ENABLED=true`.
6. Установите `deploy/vpn-bot.service`.

В этой модели используйте `XRAY_APPLY_MODE=restart` (или `reload`); api-режим хелпером не
поддерживается. Полная архитектура privilege separation — в
[`security/privilege-separation-plan.ru.md`](security/privilege-separation-plan.ru.md), контракты
хелперов — в [`../deploy/helpers/README.md`](../deploy/helpers/README.md).

Первичная установка:

```bash
sudo install -o root -g root -m 0755 -d /opt/vpn-service
sudo git clone https://github.com/Egor051/vpnbot.git /opt/vpn-service
cd /opt/vpn-service

sudo python3 -m venv .venv
sudo /opt/vpn-service/.venv/bin/pip install --require-hashes -r constraints-hashed.txt

sudo deploy/create-vpn-bot-user.sh
sudo install -o vpn-bot -g vpn-bot -m 0700 -d /opt/vpn-service/data /opt/vpn-service/logs
sudo install -o root -g root -m 0600 .env.example .env
sudoedit .env
```

Установка хелперов и sudoers:

```bash
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-socks5-user /usr/local/sbin/vpn-bot-socks5-user
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-xray-apply /usr/local/sbin/vpn-bot-xray-apply
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-awg-apply /usr/local/sbin/vpn-bot-awg-apply
sudo install -o root -g root -m 0755 deploy/helpers/vpn-bot-mtproxy-apply /usr/local/sbin/vpn-bot-mtproxy-apply
sudo install -o root -g root -m 0440 deploy/sudoers.d/vpn-bot.example /etc/sudoers.d/vpn-bot
sudo visudo -cf /etc/sudoers.d/vpn-bot
```

Установка и запуск systemd-сервиса:

```bash
python deploy/check-nonroot-helper-mode.py
sudo cp deploy/vpn-bot.service /etc/systemd/system/vpn-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now vpn-bot
sudo systemctl status vpn-bot
python deploy/check-nonroot-helper-mode.py
```

Не делайте рекурсивный chown всего дерева приложения на login-пользователя в production. Не
давайте права на запись в checkout репозитория, файлы деплоя или `.venv` пользователю
`vpn-bot`; скомпрометированный процесс бота не должен иметь возможности переписать собственный
код, зависимости, units или исходники хелперов.

Если включён `MTPROTO_MODE=managed`, держите `/etc/mtproxy/vpn-bot` под владением root и
управлением хелпером. Не давайте `vpn-bot.service` права на запись в `/etc/systemd/system` или
широкий write-доступ в `/etc/mtproxy`; устанавливайте/обновляйте MTProxy drop-in и wrapper
вручную при деплое, затем запускайте `systemctl daemon-reload` вне runtime бота.

## Hysteria2 data plane (эндпоинт `hy2_auth`)

Поддержка Hysteria2 **по умолчанию выключена** и работает как отдельный data
plane, независимо от `vpn-bot.service`. Бот только пишет строки ключей в базу;
сама авторизация handshake'ов выполняется отдельным процессом `hy2_auth`,
который сервер `hysteria` вызывает по loopback HTTP. Поскольку этот процесс
читает **живую** базу, отзыв или удаление вступают в силу на следующем
handshake — нет шага apply и нет перезапуска data plane.

Устанавливаются три вещи: сам сервер `hysteria`, его HTTP-auth, указывающий на
`hy2_auth`, и systemd-юнит `vpnbot-hy2-auth.service`.

### 1. Установка systemd-юнита `hy2_auth`

У юнита одно имя — `vpnbot-hy2-auth` (файл в репо `deploy/vpnbot-hy2-auth.service`, дефолт
`HYSTERIA2_AUTH_SERVICE_NAME`). При `HYSTERIA2_ENABLED=true` в `.env` каждый
`scripts/redeploy.sh` ставит этот файл **как есть** под именем `${HYSTERIA2_AUTH_SERVICE_NAME}.service`
(хост, выбравший другое имя, его сохраняет), перезапускает с ним sidecar, если тот работал, и
откатывает файл вместе со всем остальным при неудачном деплое. В первый раз включите его один раз:

```bash
sudo systemctl enable --now vpnbot-hy2-auth
```

(До первого деплоя с включённым Hysteria2 поставьте файл вручную:
`sudo install -m0644 deploy/vpnbot-hy2-auth.service /etc/systemd/system/` и
`sudo systemctl daemon-reload`.)

Юнит запускает `python -m hy2_auth` из venv проекта, читает тот же
`/opt/vpn-service/.env`, биндится **только на loopback** (`HYSTERIA2_AUTH_LISTEN`,
по умолчанию `127.0.0.1:8444`) и открывает базу **только на чтение** (`mode=ro`).
Он не запускает sudo-хелперов, поэтому полностью захардижен
(`NoNewPrivileges=yes`, `ProtectSystem=strict`, syscall-фильтр `@system-service`
и т.д.) и должен продолжать работать, даже когда `vpn-bot.service` остановлен.

> **WAL / `ReadWritePaths` (обязательно).** Бот держит `vpn.db` в режиме WAL, и
> *читатель* WAL обязан мочь писать индекс разделяемой памяти (`-shm`) и sidecar
> `-wal` — даже если он только читает строки. Поэтому юнит выдаёт
> `ReadWritePaths=/opt/vpn-service/data` (а не `ReadOnlyPaths`); при каталоге
> данных только-на-чтение SQLite не сможет открыть эти sidecar'ы и упадёт с
> `unable to open database file` / `SQLITE_CANTOPEN`, отклоняя каждый handshake.
> Это **не** ослабляет гарантию read-only для самих данных: приложение открывает
> коннекшен с `mode=ro`, поэтому любая запись в основной файл базы всё равно
> бросает ошибку — read-write-доступ нужен только для WAL-sidecar'ов.

### 2. Указать серверу `hysteria` на эндпоинт

`deploy/hysteria/config.yaml` — трекнутый источник истины для
`/etc/hysteria/config.yaml`: чистый QUIC на UDP/443 (без salamander-обфускации).
`tls.cert`/`tls.key` указывают на валидный сертификат Let's Encrypt для домена
сервера, который выпускает и продлевает `acme.sh` (DNS-01 через Cloudflare,
`dns_cf`). После принятия домена в «🔐 Сертификат и DNS» эти пути — потребитель
`hysteria` реестра `vpn-bot-cert`: reloadcmd acme.sh — `vpn-bot-cert deploy`, он
раскладывает пару и рестартит `hysteria-server` ([certificate.ru.md](certificate.ru.md));
до того это делают ручной `--install-cert` и его reloadcmd. Вручную править
cert/key не нужно.

**Никогда не копируйте файл из репозитория напрямую (`cp`)** — его
`trafficStats.secret` это плейсхолдер, и голый `cp` затирает живой
stats-секрет, из-за чего `hysteria-server` начинает отвечать 401 на
stats/online/kick-запросы бота (тихо — сам data plane при этом стартует
нормально). Устанавливайте файл через:

```bash
sudo bash deploy/hysteria/install-config.sh
```

Скрипт копирует `deploy/hysteria/config.yaml` в `/etc/hysteria/config.yaml`
и подставляет в плейсхолдер `HYSTERIA2_STATS_SECRET` из `.env`, так что
установленный файл всегда несёт настоящий секрет — см.
[2b](#2b-опционально-traffic-stats-api--трафик-онлайн-kick-при-отзыве) ниже
про эту переменную (скрипт fail-closed, если её нет в `.env`). Сервис
`hysteria-server` он не рестартит.

`HYSTERIA2_PORT` в `.env` обязан совпадать с портом `listen` в конфиге — бот
собирает клиентские ссылки только из `HYSTERIA2_PORT`, он не темплейтит и не
применяет этот файл. Перед рестартом сервиса запускайте
`deploy/hysteria/preflight-udp443.sh` (fail-closed, если UDP/443 занят
чужим процессом; TCP/443, т.е. Xray, игнорируется). Запускайте
`hysteria-server.service` после `vpnbot-hy2-auth` (юнит объявляет
`Before=hysteria-server.service`).

### 2b. (Опционально) Traffic Stats API — трафик, онлайн, kick при отзыве

Per-key счётчики трафика, счётчик онлайн-клиентов и мгновенный разрыв сессии при
отзыве требуют **Traffic Stats API** Hysteria2 — отдельного аутентифицируемого
HTTP-сервера, который поднимает сам `hysteria-server`, уже объявленного в
`deploy/hysteria/config.yaml`:

```yaml
trafficStats:
  listen: 127.0.0.1:9999     # должно совпадать с HYSTERIA2_STATS_LISTEN (только loopback)
  secret: "<random-secret>"  # плейсхолдер — install-config.sh подставит его из HYSTERIA2_STATS_SECRET
```

Задайте `HYSTERIA2_STATS_SECRET` (и, если меняли порт,
`HYSTERIA2_STATS_LISTEN`) в `.env`, затем повторно выполните
`sudo bash deploy/hysteria/install-config.sh`, чтобы подставить секрет. Бот
только *читает* этот API и делает `POST /kick`, пока в сети есть кто-то с
отозванным, удалённым или истёкшим ключом
([как](hysteria.ru.md#открытая-сессия-после-отзыва)). Оставьте
`HYSTERIA2_STATS_SECRET` пустым, чтобы отключить —
`install-config.sh` всё равно установит файл (с предупреждением): тогда
hy2-ключи не показывают трафик/онлайн, а отзыв блокирует только новые
хендшейки (живая сессия доживает до переподключения). Все переменные
`HYSTERIA2_STATS_*` и `ANOMALY_HYSTERIA2_MAX_CONN` — в
[Конфигурации → Hysteria2](configuration.ru.md#hysteria2).

### 2c. (Опционально) Маскарад-decoy

`deploy/hysteria/config.yaml` также объявляет masquerade — реверс-прокси, а не статический каталог:

```yaml
masquerade:
  type: proxy
  proxy:
    url: https://127.0.0.1:8443
    rewriteHost: false
    insecure: true
```

Проба, которая не завершает Hysteria2-handshake, реверс-проксируется на этот локальный
HTTPS-листенер по существующему UDP/443 QUIC-пути и получает настоящий сайт вместо разрыва. Листенер
— *тот же* loopback-vhost, который Xray REALITY использует как self-steal-цель, поэтому обе
плоскости отвечают пробе одним docroot'ом и второй копии, которую надо держать в синхроне, просто
нет. *Контент* сайта **не** трекается в репозитории.

Прежняя раскладка `masquerade.type: file` (отдача из `/etc/hysteria/masq`) инструментарием
по-прежнему поддерживается, но по умолчанию не ставится: ей нужно зеркалировать docroot во второй
каталог. На таком хосте зеркалирование — это
[`deploy/vpn-bot-decoy-freshen.sh`](../deploy/vpn-bot-decoy-freshen.sh), запускаемый из cron; при
прокси-раскладке тот же скрипт видит `masquerade.type: proxy` и шаг пропускает. См.
[Hysteria2 → Как decoy держится в синхроне](hysteria.ru.md#как-decoy-держится-в-синхроне-vpn-bot-decoy-freshensh).
`listenHTTP`/`listenHTTPS` намеренно **не** настроены:
они открыли бы отдельные plaintext TCP-листенеры `:80`/`:443`, а TCP/443 на этом хосте уже занят
Xray REALITY.

### 3. Поведение fail-closed и health

- Эндпоинт **всегда отвечает HTTP 200** с `{"ok": <bool>, "id": "<label>"}`,
  чтобы `hysteria` никогда не видел 5xx. `ok` равно `false` для
  неизвестного/отозванного токена, битого тела или сбоя базы — он всегда
  отказывает **закрыто** (fail-closed).
- Неподошедший токен логируется тихо (debug); сбой базы (locked, corrupt)
  логируется на уровне **error** со счётчиком сбоев, поэтому сломанный data plane
  виден в `journalctl -u vpnbot-hy2-auth`, а не прячется за безобидными отказами.
- `GET /healthz` делает пробный read: **200** `{"ok": true}`, когда база читается,
  и **503** `{"ok": false}`, когда нет — пригодно для watchdog или ручного
  `curl http://127.0.0.1:8444/healthz`.
- `scripts/deploy.sh` в Phase 2 **перезапускает этот юнит** на каждом деплое, если до деплоя он
  был активен (имя юнита читается из `HYSTERIA2_AUTH_SERVICE_NAME`, поэтому переименованный юнит
  тоже покрыт), — чтобы изменения в `hy2_auth/` реально дошли до работающего процесса; ручного
  рестарта после деплоя не требуется. Поскольку эндпоинт fail-closed, те несколько секунд, что он
  лежит, **отклоняют все новые Hysteria2-хендшейки**: установленные сессии не затрагиваются и
  клиенты повторяют попытку, но это ещё одна причина деплоить в спокойное окно. Полная политика —
  в [ранбуке](operations.ru.md#деплой-перезапускает-и-sidecar-юниты).

См. [Конфигурация → Hysteria2](configuration.ru.md#hysteria2) по переменным
`.env`, включая `HYSTERIA2_INSECURE` (по умолчанию `false` — сертификат
сервера валиден, клиентам не нужно пропускать проверку TLS).

## Smoke-чеклист после деплоя

1. `python deploy/check-nonroot-helper-mode.py` проходит.
2. `systemctl show vpn-bot -p User -p Group -p RuntimeDirectory -p NoNewPrivileges -p ReadWritePaths` показывает `vpn-bot`, `vpn-bot`, `vpn-bot`, без включённого `NoNewPrivileges` и только ожидаемые writable paths.
3. `sudo -u vpn-bot test ! -w /opt/vpn-service/.venv && sudo -u vpn-bot test ! -w /opt/vpn-service/deploy`.
4. `sudo visudo -cf /etc/sudoers.d/vpn-bot` проходит и файл не содержит `NOPASSWD: ALL`.
5. Выдайте/отзовите один тестовый ключ Xray или AWG и один proxy access для включённого backend, затем проверьте `journalctl -u vpn-bot -n 100 --no-pager` на ошибки хелпера или утечку секретов.

> Чекер `deploy/check-nonroot-helper-mode.py` — обязательный preflight и postflight инструмент
> для non-root privilege-helper модели. В root+api mode он сообщает `FAIL: User=root`, что
> ожидаемо — пропустите его и используйте `systemctl status vpn-bot` плюс диагностику
> администратора в боте. См. [Эксплуатация → Healthcheck-инструмент](operations.ru.md).

## `deploy.sh`: тестовый гейт, отметка Phase 1 и маркеры шагов

Обе роли не ставят ревизию, которая не прошла тесты. Обычно это [вердикт CI](#вердикт-ci-вместо-набора-тестов); если
его нет, Phase 1 сама гоняет ruff, compileall и весь pytest этой ревизии в test venv под
`/var/lib/vpn-bot-deploy/` (никогда не в prod venv).
Оба venv собираются с проверкой хэшей из `constraints-hashed.txt` (`pip install --require-hashes`,
как в `install.sh`): test venv — в Phase 1, prod venv — в Phase 2 и при откате версии. Только
цель отката старше 2026-11-15, в которой нет `constraints-hashed.txt`, ставится по
`requirements.txt` + `constraints.txt` с `WARN` (версии закреплены, байты не проверяются).

Ещё Phase 1 до любых изменений отклоняет `PYTHONOPTIMIZE` в `.env` (любое значение, кроме
пустого или `0`). Бот, `vpn-bot-subscription` и `hy2-auth` читают `.env` и не стартуют под
`python -O` / `PYTHONOPTIMIZE` (`utils/optimize_guard.py`, exit 78): `-O` вырезает assert'ы,
которые проверяют их инварианты.

### ensurepip

`python3 -m venv` нужен `ensurepip`, который Debian и Ubuntu поставляют отдельно от `python3`, в
`python3.X-venv`. Свежий relay на Ubuntu 24.04 на этом остановился («ensurepip is not available …
apt install python3.12-venv»): `scripts/install.sh --relay` никогда не ставил `python3-venv` (его
список пакетов relay был `git ca-certificates curl nftables`; режим main-сервера ставил всегда).
Теперь:

- до сборки test venv (на relay он нужен только для полного набора) `deploy.sh` проверяет `python3 -m ensurepip --version`; если его нет — ставит
  `python3.X-venv` для найденного `python3` (`apt-get -y`, `DEBIAN_FRONTEND=noninteractive`, один
  `apt-get update` и повтор, если индекс пакетов его не знает) и проверяет снова — и в `CHECK=1`
  тоже: без него гейт не запустить, а в самом деплое ещё ничего не изменено. Если поставить не
  удалось — деплой останавливается здесь же с командой, которую выполнить (`apt install
  python3.12-venv`), `reason=no_venv`;
- `install.sh --relay` ставит `python3-venv` вместе с остальными пакетами relay.

### Вердикт CI вместо набора тестов

Весь набор GitHub уже прогнал на том самом коммите, который ставит сервер; на 1 vCPU его повтор идёт больше
40 минут (he2, 2026-12-16). Поэтому Phase 1 спрашивает по порядку: [отметка](#отметка-phase-1), вердикт CI, и
только без них — полный набор. Вопрос задаёт `deploy/ci-verdict.py` под `python3 -I`: `GET
/repos/<owner>/<repo>/actions/workflows/ci.yml/runs?event=push&branch=main&head_sha=<sha>` без токена, 15 секунд,
не больше двух попыток, не больше 1 МБ, без редиректов. Подходит только прогон с полным sha коммита, `event=push`,
`head_branch=main` и `head_repository` этого же репозитория; из нескольких — с наибольшим `run_number`.

| Вердикт CI | Что делает деплой |
|---|---|
| прошёл | набор пропущен, вместо него [smoke](#smoke-и-миграция-копии-базы): `[deploy:skip tests] CI green: run <id>, commit <sha12>` |
| ещё идёт | стоп `ci_pending`, ничего не изменено. В боте — ссылка на прогон и «🔄 Проверить ещё раз» |
| упал только `Dependency Audit` | как «прошёл», с `WARN` и `[deploy:warn ci_audit]`: уязвимость в закреплённой зависимости от выбора версии не зависит |
| упало что-то ещё | стоп `ci_failed`: до трёх имён джобов и ссылка на прогон |
| нет прогона, `cancelled`, `timed_out` и прочее; нет сети, лимит API, битый ответ; `origin` не на github.com | полный набор здесь, как раньше; строка `tests: the whole suite runs on this host — …` говорит почему |

- Репозиторий берётся из `git remote get-url origin`. Адреса API в настройках нет: подменить GitHub на сервере нечем.
- Вердикт спрашивается до сборки test venv, поэтому стоп приходит сразу.
- Красный `Dependency Audit` принимается, только если в том же прогоне прошли тесты (или джоб `already-tested` нашёл
  это дерево уже проверенным). Имена джобов упавшего прогона не прочитались — считается, что упали тесты.
- В `CHECK=1` оба стопа — находки: остальные проверки доходят до конца.
- `FORCE_TESTS=1` вердикт не спрашивает и гоняет набор всегда.

### Smoke и миграция копии базы

CI работает на другой машине. То, чего он знать не может, проверяет сам сервер, в шаге `checks`, до любых
изменений; каждый процесс Python идёт с пустым окружением и под [лимитом памяти тестов](#лимит-памяти-тестов-phase-1).

**Smoke** (`deploy/phase1-smoke.py`) — только когда набор пропущен по вердикту CI. На основном сервере: compileall
рантайм-пакетов и импорт всех их модулей, `main` и `init_db` в одном процессе. На relay рантайм бота не работает,
поэтому там нет ни venv, ни PyPI: `bash -n` для bash-хелперов роли relay и компиляция python-хелперов системным
`python3 -I`. Провал — стоп `smoke`, `reason=checks`.

**Миграция копии живой базы** (`deploy/db-migration-check.py`) — только основной сервер, в каждой Phase 1, каким бы
путём ни прошли тесты; [откат версии](#путь-назад-rollback_archive-rollback_list-deploy_rollback) её не запускает.
Копия `vpn.db` (`sqlite3 .backup`, файл 0600 в каталоге 0700 под `/var/lib/vpn-bot-deploy`, перед ней проверяется
свободное место) проходит `Database.connect()` и `bootstrap()` нового кода; затем версия схемы — та, что нужна коду,
`PRAGMA integrity_check` — ok, `foreign_key_check` не находит новых нарушений. Каталог удаляется при любом выходе,
живая база, её `-wal`, `-shm` и их владелец не меняются. Провал — стоп `db_migration`: в тексте ошибка SQLite и место
в коде, данных из таблиц нет. Так сломанная миграция находится, пока бот ещё работает: v33 (#269) прошла Phase 1 и
упала уже после его остановки.

Один test venv служит обоим путям. Его `.constraints-stamp` помнит состав: `runtime` (только
`constraints-hashed.txt`) хватает для smoke и миграции, `full` (и `constraints-dev-hashed.txt`) — ещё и для набора.
Из `runtime` он достраивается, когда нужен набор.

### Отметка Phase 1

Рекомендованный порядок — `CHECK=1`, потом деплой. Прогон `CHECK=1`, в котором **прошли тесты**, пишет
`/var/lib/vpn-bot-deploy/phase1-ok` (root, 0600, атомарно). Отметка ручается за одно из двух: «CI зелёный и smoke
прошёл» или «набор прошёл здесь». Без неё деплой сразу после проверки спросил бы GitHub ещё раз и, если тот как раз
недоступен, неожиданно начал бы прогон на 40 минут. Пишется она и тогда, когда другая проверка остановила бы деплой:
расхождение сервера с репозиторием результата тестов не меняет ([drift.ru.md](drift.ru.md)):

```
version=1
sha=<проверенный коммит>
constraints=<sha256 constraints-hashed.txt + constraints-dev-hashed.txt>
python=<версия python3>
role=<main|relay>
audit=red            # только если в CI красный Dependency Audit: деплой повторит предупреждение
at=<epoch>
```

Настоящий деплой того же коммита, constraints, `python3` и роли в пределах `PHASE1_STAMP_TTL`
секунд (по умолчанию 7200) не спрашивает CI, не гоняет ни набор, ни smoke и пишет, на какую отметку опёрся:

```
[deploy:skip tests] Phase 1 stamp: commit 61f291aeda88, role relay, written 2026-11-18 10:02:11 UTC (4 min ago)
[deploy] tests: SKIPPED — the Phase 1 stamp /var/lib/vpn-bot-deploy/phase1-ok vouches for them (…); FORCE_TESTS=1 runs them anyway
```

Все остальные гейты Phase 1, и миграция копии базы тоже, идут заново, как всегда: отметка ручается за тесты и
только за них.
Отметка, которая не обычный файл root с режимом 0600, игнорируется с `WARN`. `FORCE_TESTS=1`
гоняет тесты всегда; `PHASE1_STAMP_TTL=0` выключает отметку. `CHECK=1` сам на отметку не опирается, если не
попросить: `PHASE1_REUSE_STAMP=1` (так делает «⬆️ Обновить бота», чтобы повторная проверка после
исправления не начинала тесты заново). Все три ручки пробрасывает `redeploy.sh`:

```bash
sudo FORCE_TESTS=1 bash scripts/redeploy.sh
```

Relay, который деплоит релиз старше отметки, запускает `deploy.sh` этого релиза (handover), а тот
отметки не знает: тестирует, как раньше.

### Нестабильные тесты в Phase 1

he2 (1 vCPU, v3.2.1): `1 failed, 5808 passed` — тест прогресса, гонявшийся с настоящими часами, —
и деплой relay остановился; ru1 тот же тег прошёл. Теперь за прогоном pytest следует ОДИН повтор
**ровно** тех тестов, что упали, и только потом гейт решает:

- полный прогон — тот же, что всегда (`-q -p no:cacheprovider`; с выключенным кэшем `--lf`
  недоступен, поэтому 10-строчный плагин через `-p` записывает node id каждого упавшего отчёта —
  точно, в том числе параметризованный, без разбора текста pytest);
- он упал с **exit 1** pytest (упали тесты — никогда 2: прерван / ошибка сбора, 3, 4, 5) и упало
  **не больше 5** → только они запускаются ещё раз. **Зелёный** → гейт пройден: громкий блок `WARN`
  «flaky: <node id>» сразу, то же в DEPLOY OK (`!! FLAKY TESTS …`, по id на строку) и маркер
  `[deploy:warn flaky_tests] flaky: <node id>`, который бот показывает с итогом
  (`deploy_warnings`: «⬆️ Обновить агент», «⬆️ Обновить бота»). **Красный** → стоп, как раньше
  (`Phase 1 gate: pytest failed …`, `reason=tests`);
- больше 5 упавших — сломанный релиз, а не нестабильный тест: стоп без повтора.

`[deploy:tests total=N]` печатается заново с учётом повтора, чтобы «пройдено из» не перевалило за
100%. Нестабильный тест — всё равно баг: его надо чинить (тесты прогресса теперь идут на
фейковых часах — `tests/fake_timer.py`). Relay, деплоящий релиз старше этого, запускает
`deploy.sh` того релиза (handover): без повтора.

### Лимит памяти тестов Phase 1

2026-12-04: nodeid одного теста на 80 MB раздул pytest до 2160 MB на главном сервере с 961 MiB.
**Глобальный** OOM killer ядра выбирал жертву сам (`CONSTRAINT_NONE`: могли погибнуть бот или
xray), systemd (`OOMPolicy=stop`, по умолчанию) остановил весь `vpn-bot-deploy.service`, `deploy.sh`
так и не напечатал строку итога, а бот показал «Шаг деплоя: неизвестен». Теперь каждый pytest
Phase 1 — сборка, которая считает тесты, полный прогон и единственный повтор — идёт в своём
временном scope:

```
systemd-run --scope --quiet --collect --unit=vpn-bot-deploy-tests-<pid>-<n>-<random> \
  -p MemoryMax=640M -p MemorySwapMax=512M -p OOMPolicy=continue -p BindsTo=vpn-bot-deploy.service -- …
```

- **Числа.** Виртуальной памяти у хоста ~3 GB (961 MiB RAM + 2 GB swap), прод занимает ~1.2 GB;
  тестам — до 640M + 512M = 1.15 GB. Пик здорового полного прогона ~430–450 MB, а бюджет CI
  (`PYTEST_RSS_BUDGET_MB` = 550 в Makefile, `make test-rss`, см. [CLAUDE.md](../CLAUDE.md)) ниже
  этого потолка: растущий тест останавливается в CI до релиза. Оба лимита —
  knobs, их пробрасывает `redeploy.sh`: `PHASE1_TEST_MEMORY_MAX` (по умолчанию `640M`),
  `PHASE1_TEST_SWAP_MAX` (по умолчанию `512M`; `0` — тестам без swap); не размер → значение по
  умолчанию и `WARN`.
- **Первым под OOM killer.** pytest идёт с `oom_score_adj` 1000 (с лимитом и без): если памяти
  всё же не хватит всему хосту, ядро заберёт тесты, а не бота или xray.
- **Что происходит при превышении.** Ядро убивает pytest внутри его scope (`CONSTRAINT_MEMCG`);
  `OOMPolicy=continue` сохраняет жизнь маленькому читателю в scope, и он читает собственные
  `memory.events` (`oom_kill`) и `memory.peak` scope — вердикт никогда не строится на одном exit 137.
  Phase 1 сразу останавливается, **без flaky-повтора** (тест, съедающий память хоста, — не
  нестабильный тест), `reason=tests_oom`, ничего не изменено:

  ```
  [deploy][FAIL] Phase 1 gate: the test that was running (test 2731 of 7203): tests/test_x.py::test_y
  [deploy][FAIL] Phase 1 gate: pytest went over its memory limit on origin/main at test 2731 of 7203 — MemoryMax=640M MemorySwapMax=512M, peak 640 MiB; killed in its own cgroup (production untouched), no re-run: not a flaky test. Phase 1 stopped, nothing was changed
  [deploy:result failed step=tests reason=tests_oom]
  ```

  nodeid — последнего НАЧАТОГО теста (хук плагина Phase 1 пишет каждый при старте), обрезан до
  200 символов; при превышении во время сборки — «while collecting the tests». Бот показывает:
  «Причина: тесты: превышен лимит памяти — pytest убит в своём cgroup (прод не затронут), без
  повтора…», «Шаг деплоя: тесты», «Тесты: превышен лимит памяти на тесте 2731 из 7203:
  `tests/test_x.py::test_y`», «Лимит: MemoryMax=640M, MemorySwapMax=512M; пик: 640 MiB».
- **Временные файлы тестов.** Они лежат в собственном каталоге прогона (`TMPDIR`), который `deploy.sh` удаляет
  при любом исходе, и при остановленном деплое тоже; прошедший тест убирает своё сразу
  (`tmp_path_retention_policy` в `pyproject.toml`). Раньше ~120 тысяч файлов каждого прогона оставались в `/tmp`,
  и удаляла их следующая загрузка ([reboot.ru.md](reboot.ru.md#что-занимает-время-при-загрузке)).
- **Остановка деплоя по-прежнему останавливает тесты.** Scope вне cgroup юнита деплоя, поэтому
  он к нему привязан (`BindsTo=`): `systemctl stop vpn-bot-deploy` гасит и тесты. У `deploy.sh`,
  запущенного руками из shell, юнита для привязки нет.
- **Fallback.** Нет `systemd-run`, нет cgroup v2 или memory controller, пробный scope не
  стартует или в нём нет `memory.swap.max` (учёт swap выключен): тесты идут как раньше, без лимита
  (но с `oom_score_adj` 1000), и деплой из-за этого никогда не падает — `WARN` «tests: running
  WITHOUT a memory limit — <почему>», строка `tests memory : NOT limited — <почему>` в PHASE 1
  REPORT и `[deploy:warn tests_unlimited] <почему>`, который бот показывает с итогом («тесты шли
  без ограничения памяти …»).
- **Сам юнит деплоя.** `redeploy.sh` (`--pty` и `--pipe`) и юниты агента relay
  `vpn-relay-update` / `vpn-relay-uninstall` запускаются с `-p OOMPolicy=continue`
  (`systemd.service(5)`, systemd ≥ 243; в Ubuntu 24.04 — 255): OOM-kill одного процесса больше не
  заставляет systemd остановить юнит вместе с `deploy.sh`. А если деплой всё же закончился без
  строки итога, «⬆️ Обновить бота» и «⬆️ Обновить агент» спрашивают systemd (`systemctl show -p
  LoadState -p Result vpn-bot-deploy.service`, иначе журнал юнита с момента запуска: «Failed with
  result 'oom-kill'»): тогда бот пишет «деплой убит нехваткой памяти (OOM)» вместо «шаг
  неизвестен» (`reason=oom_killed`, собственная причина ожидающего, как `timeout` и `stalled`).
- **Без общего лимита ожидания.** «⬆️ Обновить бота» (`CHECK=1` плана и apply) и «⬆️ Обновить
  агент» ждут деплой, сколько он идёт: на этих хостах с 1 vCPU Phase 1 с полным набором идёт больше 40 минут, а
  общий лимит лишь объявлял медленный деплой упавшим, хотя тот шёл дальше (he2, 2026-12-16: 2580 с
  агента relay кончились на тесте 7909 из 8167). Ожидание прекращается, когда деплой 30 минут
  ничего не выводит (`DEPLOY_QUIET_LIMIT` / `UPDATE_QUIET_LIMIT`: pytest печатает символ на каждый
  тест, у каждого теста свой лимит), — `reason=stalled`, сам деплой не останавливается
  (`systemctl status vpn-bot-deploy`).

Настоящие ядро и systemd — в CI: `tests/e2e/run_phase1_oom_e2e.sh` (джоба `phase1-oom-e2e`, перед
каждым релизом и при изменении `deploy.sh`).

### Маркеры шагов и результата

`deploy.sh` печатает машиночитаемые строки, без перевода:

| Строка | Когда |
|---|---|
| `[deploy:step <i>/<n> <name>]` | начался шаг: `preflight`, `fetch`, `tests`, `checks`, `backup`, `install`, `restart`, `verify` (`CHECK=1`: первые четыре) |
| `[deploy:skip <name>] <why>` | шаг пропущен (тесты — по отметке или по [вердикту CI](#вердикт-ci-вместо-набора-тестов): `CI green: run <id>, commit <sha12>`) |
| `[deploy:tests total=<N>]` | сколько тестов собрал гейт (`pytest --collect-only`): читающие считают символы результатов pytest против этого числа — «N/M» и проценты в боте |
| `[deploy:warn <code>] <text>` | находка успешного деплоя (`upstream_preexisting`: [relay.ru.md](relay.ru.md#что-делает-scriptsredeploysh-на-relay); `flaky_tests`: [выше](#нестабильные-тесты-в-phase-1); `tests_unlimited`: [выше](#лимит-памяти-тестов-phase-1); `ci_audit`: [выше](#вердикт-ci-вместо-набора-тестов); `conntrack_missing`: [failover.ru.md](failover.ru.md#на-relay-vpn-relay-failover)) |
| `[deploy:stop <code>] <JSON>` | остановка до любых изменений: код, файл, хэш расхождения, что на сервере и в репозитории, без секретов; `CHECK=1` печатает все сразу ([коды](drift.ru.md#коды-остановок)) |
| `[deploy:diff <code> <hash>] <файл>` … `[deploy:diff end]` | полное расхождение этой остановки, строки с `\| ` в начале |
| `[deploy:result ok]` / `[deploy:result noop]` | зелёный / нечего деплоить |
| `[deploy:result failed step=<name> reason=<class>]` | почему остановился — на любом выходе: `FAIL`, ошибка под `set -e`, откат |

`<class>` — один из `busy` (lock держит другой деплой), `fetch`, `dns` / `egress` (git fetch не прошёл,
потому что хост не резолвит имена / достаёт слишком мало сетей — [проверка сети](relay.ru.md#если-у-relay-не-работает-сеть);
перед этим fetch трижды повторяется при сетевой ошибке), `preflight` (предусловие до
тестов), `no_venv` (нет ensurepip / test venv не собрать), `tests`, `tests_oom` (pytest превысил
[лимит памяти](#лимит-памяти-тестов-phase-1)), `ci_pending` / `ci_failed` ([CI](#вердикт-ci-вместо-набора-тестов) ещё
идёт / не прошёл), `checks` (гейт Phase 1), `db_migration` ([копия базы](#smoke-и-миграция-копии-базы) не обновилась),
`upstream` (relay: после рестарта upstream перестал отвечать), `rolled_back`, `failed`. Handover
relay запускает `deploy.sh` целевой ревизии, и шаги начинаются заново: читающий берёт последнюю
строку шага как текущую.

Их читает бот: «⬆️ Обновить агент» relay ([relay.ru.md](relay.ru.md#агент-vpn-relay-agent)) и
«⬆️ Обновить бота» main-сервера ([wizard.ru.md](wizard.ru.md#️-обновить-бота)) показывают причину
словами, шаг, строки деплой-лога, которые её объясняют, и где лежит полный лог — а не голое
«не удалось». У обоих читателей ОДИН классификатор (блок DEPLOY VERDICT в `scripts/vpn-relay-agent`
и `scripts/wizard/vpn-bot-wizard-update`, их идентичность закреплена
`tests/test_deploy_verdict.py`); `deploy.sh` без маркеров классифицируется по тексту. У вызывающего
старше маркеров (агент relay до v3.2.1 отдаёт только однострочное сообщение) шаг тоже читается из
текста — строка `[deploy:result …]` в нём, иначе причина через `REASON_STEPS`
(services/deploy_result.py, обратная `deploy_fail_reason`, закреплено тестом); если ничто его не
называет, бот пишет «шаг неизвестен» и не отмечает ни одного шага. Причина, шаг и находки сказаны
на языке бота; строки лога деплоя английские и лежат в свёрнутых «Технических подробностях».

### Путь назад: `ROLLBACK_ARCHIVE`, `ROLLBACK_LIST`, `DEPLOY_ROLLBACK`

У каждого бэкапа, который деплой снимает в `/var/backups/vpn-bot`, рядом лежит `.meta` (`prev_sha` —
версия в архиве, `schema`, `created`), ротируется вместе с ним. Ротация (остаются `BACKUP_KEEP`
новейших) идёт только под блокировкой деплоя: деплой, отказавшийся как busy, не удаляет ни одного архива,
даже того, из которого восстанавливает идущий `ROLLBACK_ARCHIVE`. На этом бэкапе главный сервер
откатывается через `ROLLBACK_ARCHIVE=<бэкап>` (`ROLLBACK_LIST=1` их перечисляет, только чтение), relay —
через `DEPLOY_ROLLBACK=1 DEPLOY_REF=<тег релиза>`; оба — функциями самого деплоя, их запускают
«↩️ Откатить версию» мастера и «↩️ Откатить релиз» relay. Всё об этом:
[version-rollback.ru.md](version-rollback.ru.md), [relay.ru.md](relay.ru.md#откат-релиза).
