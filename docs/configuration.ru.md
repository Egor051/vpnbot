# Справочник конфигурации

Полный справочник по каждой переменной окружения, которую разбирает `config/settings.py`.

Шаблон для копирования — [`.env.example`](../.env.example) (там каждая переменная тоже
описана комментариями). Скопируйте его в `.env` и замените placeholder'ы значениями для вашего
сервера. `BOT_TOKEN` обязателен для запуска; `ADMIN_IDS` может быть пустым — тогда первый
суперадмин забирает бота по deep link, который печатает `scripts/install.sh`
([install.ru.md](install.ru.md)). Заполните соответствующие поля Xray или AWG перед выдачей
ключей нужного типа.

Переменные, помеченные **Обязательна**, должны быть заданы до запуска; остальные имеют
указанное значение по умолчанию.

> ⚠️ **Security-sensitive переменные** помечены 🔒. Никогда не коммитьте их; храните на сервере
> в `.env` (режим `0600`, только root).

## Core

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `BOT_TOKEN` | **Да** | — | Токен Telegram Bot API из BotFather. 🔒 |
| `ADMIN_IDS` | Нет | пусто | Telegram user ID **суперадминов** через запятую. Дополнительные модераторы назначаются в боте суперадмином (переменной окружения нет). Пустое значение допустимо: фактические суперадмины — это `ADMIN_IDS` ∪ пользователи, забравшие бота одноразовой ссылкой установщика ([install.ru.md](install.ru.md#claim-первого-суперадмина)); при любом ID здесь claim инертен. Если нет ни того, ни другого, бот при старте пишет громкий WARNING `NO SUPERADMIN`. |
| `DB_PATH` | Нет | `/opt/vpn-service/data/vpn.db` | Путь к файлу базы данных SQLite — к самому файлу: символическая ссылка на его месте или на месте `-wal`/`-shm` отвергается при старте (каталог данных принадлежит пользователю-читателю, а SQLite писал бы сквозь такую ссылку). |
| `SQLITE_SYNCHRONOUS` | Нет | `FULL` | Режим synchronous SQLite: `FULL`, `NORMAL` или `EXTRA`. `FULL` безопаснее всего. |
| `LOG_DIR` | Нет | `/opt/vpn-service/logs` | Каталог для ротируемых логов. |
| `BOT_LOCK_PATH` | Нет | `/run/vpn-bot/vpn-bot.lock` | Путь к PID-локу single-instance. |
| `BOT_DROP_PENDING_UPDATES` | Нет | `false` | Сбрасывать очередь Telegram-обновлений при запуске. Полезно после простоя. |
| `TELEGRAM_API_BASE` | Нет | пусто (`api.telegram.org`) | Базовый URL сервера Bot API — для локального Bot API server или mock в CI установщика. `https`, либо `http` только на loopback-хост (токен передаётся в пути каждого запроса); без query, fragment и учётных данных. |
| `CLOUDFLARE_API_BASE` | Нет | пусто (`api.cloudflare.com/client/v4`) | Базовый URL Cloudflare API для DNS бота (services/dns.py) — для мока CI первичной настройки ([first-setup.ru.md](first-setup.ru.md)). `https` или `http` только к loopback-хосту (токен идёт в каждом запросе); без query, fragment и учётных данных. | `http://127.0.0.1:8082/client/v4` |
| `BOT_LANGUAGE` | Нет | `ru` | Язык UI бота. Поддерживается: `ru`, `en`. |
| `AUDIT_RETENTION_DAYS` | Нет | `180` | Сколько дней хранить записи audit log (0 = вечно, макс. 3650). |
| `CONFIG_BACKUP_KEEP_LAST` | Нет | `20` | Сколько config-бэкапов хранить на конфиг backend'а (1–500): AmneziaWG и остальные. У Xray своя настройка `XRAY_CONFIG_BACKUP_KEEP`. |
| `XRAY_CONFIG_BACKUP_KEEP` | Нет | `10` | Сколько бэкапов `config.json` хранит Xray-адаптер (1–500). Чистка — после каждого **успешного** изменения и только файлов с собственным шаблоном имени адаптера `config.json.<stamp>.<ns>.<token>.bak`: ваши `config.json.*.bak` и `config.json.<ns>.bak` привилегированного хелпера не трогаются (свои хелпер чистит сам, оставляя новейшие 10). Ошибка чистки — WARNING в логе бота, а не провал операции с ключом. |

## Health Endpoint

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `HEALTH_HOST` | Нет | `127.0.0.1` | Хост опционального HTTP health-эндпоинта. |
| `HEALTH_PORT` | Нет | _(отключён)_ | Порт HTTP health-эндпоинта. Не указывать для отключения. |

## Privilege Helpers (non-root развёртывание)

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `PRIVILEGE_HELPERS_ENABLED` | Нет | `false` | Включить non-root развёртывание через sudo-хелперы. Несовместимо с `XRAY_APPLY_MODE=api`. |
| `HELPER_STAGING_ROOT` | Нет | `/run/vpn-bot` | Корневой каталог staging-файлов, передаваемых sudo-хелперам. |
| `SOCKS5_USER_HELPER_PATH` | Нет | `/usr/local/sbin/vpn-bot-socks5-user` | Абсолютный путь к sudo-хелперу управления SOCKS5-пользователями. |
| `XRAY_APPLY_HELPER_PATH` | Нет | `/usr/local/sbin/vpn-bot-xray-apply` | Абсолютный путь к sudo-хелперу применения конфига Xray. |
| `AWG_APPLY_HELPER_PATH` | Нет | `/usr/local/sbin/vpn-bot-awg-apply` | Абсолютный путь к sudo-хелперу применения конфига AWG. |
| `MTPROTO_APPLY_HELPER_PATH` | Нет | `/usr/local/sbin/vpn-bot-mtproxy-apply` | Абсолютный путь к sudo-хелперу применения MTProto. |
| `PROTOCOL_UNINSTALL_HELPER_PATH` | Нет | root-модель: `deploy/helpers/vpn-bot-protocol-uninstall` из checkout; helper-режим: `/usr/local/sbin/vpn-bot-protocol-uninstall` | Абсолютный путь к root-хелперу, удаляющему протокол с сервера («Выключить и удалить с сервера» в «Модулях протоколов», см. [protocol-uninstall.ru.md](protocol-uninstall.ru.md)). Задавайте, только если хелпер лежит в другом месте. |
| `XRAY_HELPER_STAGING_DIR` | Нет | `$HELPER_STAGING_ROOT/xray` | Staging-каталог для файлов Xray-хелпера. |
| `AWG_HELPER_STAGING_DIR` | Нет | `$HELPER_STAGING_ROOT/awg` | Staging-каталог для файлов AWG-хелпера. |
| `MTPROTO_HELPER_STAGING_DIR` | Нет | `$HELPER_STAGING_ROOT/mtproxy` | Staging-каталог для файлов MTProto-хелпера. |

## Xray VLESS Reality

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `XRAY_CONFIG_PATH` | Нет | `/usr/local/etc/xray/config.json` | Путь к конфигу Xray. |
| `XRAY_SERVICE_NAME` | Нет | `xray` | Имя systemd-сервиса Xray. |
| `XRAY_APPLY_MODE` | Нет | `api` | Как применять изменения конфига Xray: `restart`, `reload` или `api`. Дефолт `api` (root, без обрыва соединений). `api` требует root и несовместим с хелперами; `restart`/`reload` используйте в non-root privilege-helper модели. |
| `XRAY_INBOUND_TAG` | Нет* | _(первый inbound)_ | Тег VLESS inbound в `config.json`. Обязателен для `api` mode. |
| `XRAY_PUBLIC_HOST` | Нет* | — | Публичный hostname/IP для подключения клиентов. Нужен для выдачи ключей. |
| `XRAY_PUBLIC_PORT` | Нет | `443` | Публичный TCP-порт для VLESS. |
| `XRAY_REALITY_PUBLIC_KEY` | Нет* | — | Публичный ключ Xray Reality (base64url). Нужен для выдачи ключей. |
| `XRAY_SNI` | Нет* | — | SNI для Reality. Нужен для выдачи ключей. |
| `XRAY_FLOW` | Нет | `xtls-rprx-vision` | VLESS flow control. |
| `XRAY_FINGERPRINT` | Нет | `chrome` | Глобальный fallback TLS-fingerprint (при создании ключа пользователь выбирает per key). Один из: `chrome`, `firefox`, `safari`, `ios`, `android`, `edge`, `360`, `qq`, `random`, `randomized`, `randomizedalpn`, `randomizednoalpn`. |
| `XRAY_NETWORK_TYPE` | Нет | `tcp` | Тип сети: `tcp` или `raw`. |
| `XRAY_SHORT_ID` | Нет* | — | Hex short ID чётной длины, до 16 символов. Обязателен, если `XRAY_MANAGE_SHORT_IDS=false`. |
| `XRAY_MANAGE_SHORT_IDS` | Нет | `false` | Разрешить боту управлять short ID автоматически. При `XRAY_APPLY_MODE=api` shortId, добавленный или удалённый вместе с ключом, применяется как и сам ключ — inbound пересобирается через API (`rmi` + `adi`), без reload Xray (у поставляемого юнита нет `ExecReload=`). Если шаг API не удался, изменение применяется через `systemctl restart` с WARNING в логе. |
| `XRAY_ALLOW_RESTART_ON_ROLLBACK` | Нет | `false` | Разрешить рестарт сервиса при rollback конфига. |
| `XRAY_STATS_SERVER` | Нет* | — | Адрес gRPC stats/API сервера Xray. Нужен для `api` mode. |
| `XRAY_STATS_INTERVAL` | Нет | `60` | Интервал (сек) фонового сбора статистики трафика Xray (0–3600; 0 отключает). `statsquery` читается без `-reset` (не сбрасывает счётчики), поэтому ручные просмотры опрашивают API напрямую; этот цикл лишь держит кэш свежим между ними, чтобы дашборд обновлялся без действий пользователя. |
| `XRAY_XHTTP_ENABLED` | Нет | `false` | Включить второй VLESS-транспорт (XHTTP) через REALITY catch-all fallback `vless-in` на loopback-inbound. При включении создание ключа предлагает VLESS (TCP) / VLESS (HTTP). |
| `XRAY_XHTTP_INBOUND_TAG` | Нет* | `vless-xhttp-reality` | Тег loopback XHTTP fallback-dest inbound в `config.json` (должен отличаться от `XRAY_INBOUND_TAG`). Обязателен при `XRAY_XHTTP_ENABLED=true`. |
| `XRAY_XHTTP_PORT` | Нет | `8443` | Оставлен для обратной совместимости; **не** используется при построении ссылок VLESS (HTTP). Ссылка идёт через публичный порт `vless-in` (`XRAY_PUBLIC_PORT`); XHTTP-inbound слушает loopback как fallback-dest REALITY. |
| `XRAY_XHTTP_PATH` | Нет | `/v1/messages/stream` | Путь XHTTP в ссылках VLESS (HTTP); должен совпадать с `xhttpSettings.path` inbound (валидируется на inbound, не в fallback). |
| `XRAY_XHTTP_MODE` | Нет | `stream-one` | Клиентский режим XHTTP в ссылках VLESS (HTTP): `auto`, `packet-up`, `stream-up`, `stream-one`. Дефолт `stream-one` (одна full-duplex h2-сессия, чище для direct REALITY); `packet-up` — для троттлинга на длинных сессиях или прохода через CDN. |
| `XRAY_SPIDER_X_POOL` | Нет | _(пусто)_ | Пул per-key REALITY spiderX (`spx`): пути через запятую, каждый начинается с `/`. Пусто — `spx` не эмитится (дефолт). См. примечание ниже. |
| `XRAY_SPIDER_X_ROTATION_HOURS` | Нет | `0` | Период ротации (часы, `0`–`720`) `spx` для VLESS-детей all-in-one подписки. `0` — выключено: каждая ссылка несёт сохранённое значение ключа. Без эффекта при пустом `XRAY_SPIDER_X_POOL`. Одиночные ключи не ротируются никогда. См. примечание ниже. |
| `XRAY_ACCESS_LOG_PATH` | Нет | _(пусто)_ | Путь к access-логу Xray для обнаружения аномалий. Пусто — отключено. |

_Legacy-aliases: `XRAY_SERVER_ADDRESS` (= `XRAY_PUBLIC_HOST`), `XRAY_SERVER_PORT` (= `XRAY_PUBLIC_PORT`), `XRAY_PUBLIC_KEY` (= `XRAY_REALITY_PUBLIC_KEY`), `XRAY_SERVER_NAME` (= `XRAY_SNI`)._

> Разовая серверная настройка транспорта VLESS (HTTP) описана в
> [`xray-xhttp-inbound.ru.md`](xray-xhttp-inbound.ru.md). У VLESS (HTTP) нет своего публичного
> порта: `vless-in` (`:443`) терминирует REALITY и через **дефолтный catch-all** `fallback`
> форвардит на loopback XHTTP-inbound, где валидируется путь. Path-based fallback **не** матчит
> HTTP/2 XHTTP (h2 `:path` лежит в HPACK), поэтому catch-all обязателен.

> **Профили транспорта по ключу.** `XRAY_XHTTP_MODE` задаёт клиентский `mode` только
> для профиля **base**. Флоу создания ключа VLESS (HTTP) предлагает три клиентских
> профиля — **base** / **multi** (мультиподключение) / **antisib** (анти-блокировка), —
> которые переопределяют `mode` и добавляют тюнинг `xhttpSettings.extra` в генерируемую
> ссылку (без изменений на сервере; профиль хранится по ключу). См.
> [`xray-xhttp-inbound.ru.md`](xray-xhttp-inbound.ru.md#клиентские-профили-транспорта-vless-http).

> **Per-key spiderX (`XRAY_SPIDER_X_POOL`).** spiderX — чисто **клиентский** параметр
> REALITY: он добавляется в клиентские ссылки VLESS как `&spx=<url-encoded>` и **никогда**
> не пишется в серверный inbound — `config.json` не трогается, xray не перезапускается.
> XTLS рекомендует уникальное значение на каждого клиента, поэтому вместо глобальной
> константы каждый ключ берёт значение из этого пула, выбранное **детерминированно** по
> хэшу UUID ключа (стабильно между перезапусками и воспроизводимо). Значение хранится по
> ключу в колонке `vpn_keys.spider_x` (nullable; `NULL` = не эмитить, полная обратная
> совместимость со старыми ключами). Пустая или незаданная переменная ничего не меняет.
> Если задать — при следующем старте существующие xray-ключи **backfill**-ятся
> (идемпотентно; уже проставленные значения не перезаписываются), поэтому включать
> можно в любой момент, не только при апгрейде на v31. Каждый путь должен начинаться
> с `/` (проверяется при старте). Пока пул используется, выкладка сайта-приманки из
> «🧙 Мастер настройки → 🌐 Сайт» ставит в него страницы нового сайта и переразлагает
> ключи, чьего сохранённого значения на сайте больше нет; сам backfill по-прежнему ничего
> не перезаписывает ([site.ru.md](site.ru.md#spiderx-следует-за-сайтом)).

> **Ротация spiderX для детей подписки (`XRAY_SPIDER_X_ROTATION_HOURS`).** При дефолтном
> `0` ничего не меняется: каждая VLESS-ссылка — одиночная или внутри подписки — несёт
> сохранённый `vpn_keys.spider_x`, побайтно. При значении `> 0` (и непустом пуле)
> VLESS-дети all-in-one bundle вместо этого получают значение, которое **проходит по пулу
> со временем**, по одной записи за период (`24` — раз в сутки):
>
> - каждый ключ идёт по пулу в своём порядке, `sorted(pool, key=sha256(f"{uuid}|{path}"))`,
>   со своего смещения `start = sha256(f"{uuid}|start") % len(pool)`;
> - каждый ключ переключается в свою секунду периода,
>   `phase = sha256(f"{uuid}|phase") % period`, поэтому ключи одной подписки не меняются разом;
> - в момент `now` (unix) значение равно `order[(start + (now + phase) // period) % len(pool)]` —
>   соседние периоды никогда не повторяют значение, а любые `len(pool)` подряд идущих
>   периодов обходят весь пул. Пул из одной записи — константа; дубли в пуле игнорируются.
>
> Все входы — SHA-256 от UUID ключа (никогда не per-process `hash()` Python и не `random`),
> поэтому эндпоинт подписки и бот — два разных процесса — отдают **одно и то же значение
> для одного ключа в одну и ту же секунду**. Значение вычисляется при рендере ссылки и
> **нигде не сохраняется**: ни записей в БД, ни фоновых задач, ни изменений схемы;
> `vpn_keys.spider_x` сохраняет свою роль (значение при выключенной ротации и единственное
> значение одиночного ключа). Какие ключи ротируются, решает то, что рендерится, а не поле
> ключа: рендерер подписки знает, что каждый отдаваемый им ключ — ребёнок bundle; экран
> «Конфиг» одиночного ключа в боте спрашивает у БД, владеет ли этой строкой bundle (тот же
> предикат, которым список ключей скрывает детей), и только при включённой ротации.
> Hysteria2, AmneziaWG и заголовки подписки не затрагиваются. Клиент получает новое значение
> при следующем обновлении подписки (`SUBSCRIPTION_UPDATE_INTERVAL_HOURS`). Настройка
> читается один раз при старте — после изменения перезапустите **оба** юнита: `vpn-bot` и
> `vpn-bot-subscription`.

## AmneziaWG

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `AWG_CONFIG_PATH` | Нет | `/etc/amnezia/amneziawg/awg0.conf` | Путь к серверному конфигу AWG. |
| `AWG_INTERFACE` | Нет | `awg0` | Имя сетевого интерфейса AWG/WireGuard. |
| `AWG_NETWORK` | Нет | `10.0.0.0/24` | IPv4-подсеть VPN. |
| `AWG_SERVER_ADDRESS` | Нет | `10.0.0.1` | IPv4-адрес сервера внутри VPN-подсети. |
| `AWG_ENDPOINT_HOST` | Нет* | — | Публичный hostname/IP для AWG endpoint. Нужен для выдачи ключей. |
| `AWG_ENDPOINT_PORT` | Нет* | `0` | Публичный UDP-порт для AWG endpoint (0–65535). Для выдачи AWG-ключа нужен порт 1–65535, поэтому значение по умолчанию `0` надо заменить. |
| `AWG_SERVER_PUBLIC_KEY` | Нет | _(пусто)_ | Публичный ключ сервера AWG (base64). Показывается в клиентских конфигах; управляющие символы отвергаются. |
| `AWG_DNS` | Нет | `1.1.1.1` | DNS-сервер для AWG-клиентов. |
| `AWG_MTU` | Нет | _(авто)_ | MTU клиентского интерфейса AWG (576–1500). Пусто — пусть решает клиент. |
| `AWG_ALLOWED_IPS` | Нет | `0.0.0.0/0, ::/0` | Allowed IPs для маршрутизации AWG-клиента (по умолчанию full-tunnel). |
| `AWG_PERSISTENT_KEEPALIVE` | Нет | `25` | Интервал keepalive в секундах (0–86400). |
| `AWG_USE_PRESHARED_KEY` | Нет | `true` | Генерировать и включать preshared key для каждого клиента. |
| `AWG_STATS_INTERVAL` | Нет | `60` | Интервал (сек) фонового сбора статистики трафика (0–3600). |

_Legacy-alias: `AWG_CLIENT_DNS` (= `AWG_DNS`)._

## SOCKS5 / Dante

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `SOCKS5_ENABLED` | Нет | `false` | Включить SOCKS5 proxy backend. |
| `SOCKS5_HOST` | Нет* | _(пусто)_ | Публичный host для SOCKS5 (нужен при `SOCKS5_ENABLED=true`). |
| `SOCKS5_PORT` | Нет* | — | Публичный порт для SOCKS5 (1–65535). **Обязателен** при `SOCKS5_ENABLED=true` — встроенного значения по умолчанию нет; в `.env.example` стоит `31337`. |
| `SOCKS5_LOGIN_PREFIX` | Нет | `vpn_socks_` | Префикс для всех управляемых Linux-пользователей. Должен быть уникальным и неуниверсальным. |
| `SOCKS5_SYSTEM_USER_SHELL` | Нет | `/usr/sbin/nologin` | Shell для управляемых SOCKS5 Linux-пользователей. |
| `SOCKS5_SERVICE_NAME` | Нет | `danted` | Имя systemd-сервиса Dante. |
| `SOCKS5_PUBLIC_NAME` | Нет | `SOCKS5 Proxy` | Отображаемое имя в UI бота. |
| `SOCKS5_NOTE` | Нет | `SOCKS5 Dante proxy on server` | Описание в карточках proxy access. |

## MTProto Proxy

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `MTPROTO_ENABLED` | Нет | `false` | Включить MTProto proxy backend. |
| `MTPROTO_MODE` | Нет | `static` | Режим: `static` (общий секрет) или `managed` (персональные секреты). |
| `MTPROTO_HOST` | Нет* | _(пусто)_ | Публичный host для MTProto (нужен при `MTPROTO_ENABLED=true`). |
| `MTPROTO_PORT` | Нет | `8443` | Публичный порт для MTProto. |
| `MTPROTO_SECRET` | Нет* | _(пусто)_ | 🔒 Общий MTProto-секрет (нужен при `MTPROTO_MODE=static` и включённом backend): 32 hex-символа. Ключ с префиксом `dd`, fake-TLS секрет `ee` и их base64 принимаются и нормализуются (префикс `dd` снимается — вариант 2 добавляет его сам; секрет `ee` даёт одну ссылку). Значение в неизвестном формате выключает статические ссылки с WARNING — бот стартует, панель прокси показывает формат («статический секрет»), Phase 1 деплоя печатает формат, но не секрет. |
| `MTPROTO_PUBLIC_NAME` | Нет | `Telegram MTProto Proxy` | Отображаемое имя в UI бота. |
| `MTPROTO_NOTE` | Нет | `MTProto proxy for Telegram` | Описание в карточках proxy access. |
| `MTPROTO_STATS_URL` | Нет | _(пусто)_ | URL эндпоинта статистики MTProto. |
| `MTPROTO_SERVICE_NAME` | Нет | `mtproxy` | Имя systemd-сервиса MTProxy. |
| `MTPROTO_BINARY_PATH` | Нет | `/usr/local/bin/mtproto-proxy` | Путь к бинарнику MTProto proxy. |
| `MTPROTO_RUN_USER` | Нет | `mtproxy` | Пользователь, под которым работает процесс MTProto proxy. Никогда не root: пустое значение, `root`, `0` или любой аккаунт с uid 0 заменяются выделенным системным пользователем `mtproxy` (с WARNING; deploy создаёт его там, где MTProxy включён). |
| `MTPROTO_RUN_GROUP` | Нет | `mtproxy` | Группа процесса MTProto proxy. Никогда не root: пустое значение, `root`, `0` или группа с gid 0 становятся `mtproxy`, с WARNING. |
| `MTPROTO_CONFIG_DIR` | Нет | `/etc/mtproxy` | Каталог базовых конфигов MTProxy. |
| `MTPROTO_PROXY_SECRET_PATH` | Нет | `/etc/mtproxy/proxy-secret` | Путь к файлу `proxy-secret` MTProxy. |
| `MTPROTO_PROXY_MULTI_CONF_PATH` | Нет | `/etc/mtproxy/proxy-multi.conf` | Путь к файлу `proxy-multi.conf` MTProxy. |
| `MTPROTO_MANAGED_DIR` | Нет | `/etc/mtproxy/vpn-bot` | Каталог для bot-managed файлов MTProto. |
| `MTPROTO_MANAGED_SECRETS_PATH` | Нет | `$MTPROTO_MANAGED_DIR/managed-secrets.json` | 🔒 Путь к managed secrets JSON. |
| `MTPROTO_MANAGED_ENV_PATH` | Нет | `$MTPROTO_MANAGED_DIR/mtproxy.env` | Путь к managed env-файлу MTProxy. |
| `MTPROTO_MANAGED_WRAPPER_PATH` | Нет | `/opt/vpn-service/scripts/run-mtproxy-managed` | Путь к wrapper-скрипту managed-режима. |
| `MTPROTO_BACKUP_DIR` | Нет | `$MTPROTO_MANAGED_DIR/backups` | Каталог бэкапов managed-файлов MTProto. |
| `MTPROTO_INTERNAL_STATS_PORT` | Нет | `8888` | Внутренний stats-порт MTProxy (1–65535). |
| `MTPROTO_WORKERS` | Нет | `1` | Количество worker-процессов MTProxy (1–1024). |
| `MTPROTO_APPLY_TIMEOUT_SECONDS` | Нет | `10` | Таймаут (сек) на apply + health check (1–3600). |
| `MTPROTO_ROLLBACK_ON_APPLY_FAILURE` | Нет | `true` | Автоматически восстанавливать бэкап при ошибке apply. |
| `MTPROTO_KEEP_LAST_BACKUPS` | Нет | `10` | Сколько managed-бэкапов хранить (0–1000). |

## Hysteria2

Hysteria2 работает как отдельный data plane (сервер `hysteria` плюс отдельный
эндпоинт `hy2_auth`), независимо от процесса бота. Эти переменные нужны только
чтобы бот собирал клиентские ссылки и гейтил выдачу. Hysteria2 работает на
чистом QUIC поверх UDP/443 (см. `deploy/hysteria/config.yaml`) — salamander-
обфускация убрана; `HYSTERIA2_OBFS_PASSWORD` задепрекейчен и игнорируется.

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `HYSTERIA2_ENABLED` | Нет | `false` | Включить выдачу Hysteria2-ключей в боте. Data plane работает независимо. |
| `HYSTERIA2_HOST` | Нет* | — | Публичный хост/IP, к которому подключаются клиенты. Нужен для выдачи ключей. |
| `HYSTERIA2_PORT` | Нет | `443` | Публичный UDP-порт сервера Hysteria2 (1–65535). Сосуществует с Xray REALITY на TCP/443. |
| `HYSTERIA2_SNI` | Нет* | — | TLS SNI в клиентской ссылке. Должен совпадать с CN/SAN серверного сертификата. Нужен для выдачи ключей. |
| `HYSTERIA2_OBFS_PASSWORD` | Нет | — | **Задепрекейчен** — salamander-обфускация убрана; значение парсится (чтобы существующий `.env` не ронял старт), но больше не используется. 🔒 |
| `HYSTERIA2_INSECURE` | Нет | `false` | Ставит `insecure=1` в ссылку (пропуск проверки TLS-сертификата на клиенте). См. ниже. |
| `HYSTERIA2_AUTH_LISTEN` | Нет | `127.0.0.1:8444` | Loopback `host:port`, который слушает эндпоинт `hy2_auth`. Хост обязан быть loopback. |
| `HYSTERIA2_STATS_LISTEN` | Нет | `127.0.0.1:9999` | Loopback `host:port` Traffic Stats API. Должен совпадать с `trafficStats.listen` в `config.yaml`; хост обязан быть loopback. |
| `HYSTERIA2_STATS_SECRET` | Нет | — | Секрет Traffic Stats API; ОБЯЗАН совпадать с `trafficStats.secret` в `config.yaml`. Пусто — трафик/онлайн/kick для hy2 отключены. 🔒 |
| `HYSTERIA2_STATS_INTERVAL` | Нет | `60` | Интервал фонового сбора статистики hy2 в секундах (0–3600; 0 отключает цикл). |
| `HYSTERIA2_SERVICE_NAME` | Нет | `hysteria-server` | systemd-юнит сервера Hysteria2, проверяется админ-диагностикой (`systemctl is-active`). |
| `HYSTERIA2_AUTH_SERVICE_NAME` | Нет | `vpnbot-hy2-auth` | systemd-юнит эндпоинта `hy2_auth`, проверяется админ-диагностикой; `scripts/deploy.sh` ставит `deploy/vpnbot-hy2-auth.service` под этим именем (пока включён `HYSTERIA2_ENABLED`). |
| `HYSTERIA2_CONFIG_PATH` | Нет | `/etc/hysteria/config.yaml` | Путь к конфигу hysteria-server; кладётся в офсайт recovery-архив (если recovery включён), чтобы пересозданный сервер восстановил data plane. Отсутствующий файл пропускается. |
| `HYSTERIA2_HEALTH_INTERVAL` | Нет | `60` | Частота (сек) опроса `hy2_auth` `GET /healthz`, отражается в записи **Hysteria2: OK/DEGRADED** на дашборде/в health (0–3600; 0 отключает). Активно только при `HYSTERIA2_ENABLED`. |

### Паритет по backend health и диагностике

При `HYSTERIA2_ENABLED=true` бот доводит Hysteria2 до паритета с Xray/AWG по
операционной наблюдаемости: панель админ-**диагностики** запускает `systemctl
is-active` для `HYSTERIA2_AUTH_SERVICE_NAME` и `HYSTERIA2_SERVICE_NAME`, а фоновый
цикл опрашивает `hy2_auth` `GET /healthz` каждые `HYSTERIA2_HEALTH_INTERVAL`
секунд и обновляет запись **Hysteria2: OK/DEGRADED** в backend health на
дашборде. Это сигнал только о живости data plane — так как выдача/отзыв
Hysteria2 — это чистые записи в `vpn.db` без шага apply, статус `DEGRADED`
никогда не блокирует выдачу или отзыв ключей (в отличие от Xray/AWG, где
degraded-бэкенд блокирует мутации).

> **Важно — трафик, счётчик онлайна и kick при отзыве по-прежнему требуют
> Traffic Stats API** (`HYSTERIA2_STATS_SECRET`, ниже). Эти данные можно получить
> только из собственного Traffic Stats API `hysteria-server`, который оператор
> включает в `config.yaml`; бот не может получить их из другого источника.
> Поэтому полный паритет по наблюдаемости *условен* — он требует настройки этого API.

### Traffic Stats API (`HYSTERIA2_STATS_*`) — трафик, онлайн, kick при отзыве

В отличие от `hy2_auth` (который только аутентифицирует хендшейки), per-key
счётчики трафика, счётчик онлайн-клиентов и мгновенный разрыв сессии при отзыве
обслуживает **Traffic Stats API** Hysteria2 — отдельный аутентифицируемый
HTTP-сервер, который поднимает сам `hysteria-server`. Включите его в
`/etc/hysteria/config.yaml`:

```yaml
trafficStats:
  listen: 127.0.0.1:9999   # должно совпадать с HYSTERIA2_STATS_LISTEN (только loopback)
  secret: s3cret           # должно совпадать с HYSTERIA2_STATS_SECRET
```

Бот только *читает* API (`GET /traffic`, `GET /online`) и делает `POST /kick`
при отзыве/удалении/истечении ключа. Без `HYSTERIA2_STATS_SECRET` hy2-ключи не
показывают трафик и онлайн, а отзыв блокирует только новые хендшейки (живая
сессия доживает до переподключения) — поведение до Stats API. `id` из API — это
stats-label ключа (`hy2_<rnd>`), тот же, что возвращает `hy2_auth`.

### `HYSTERIA2_INSECURE` — по умолчанию выключен (валидный сертификат)

Сервер предъявляет валидный сертификат Let's Encrypt для `HYSTERIA2_SNI`,
который выпускает и продлевает `acme.sh` (DNS-01 через Cloudflare, `dns_cf`), а раскладывает бот —
см. [certificate.ru.md](certificate.ru.md) и `deploy/hysteria/config.yaml`. С настоящим сертификатом клиентам не нужно
пропускать проверку TLS, поэтому `HYSTERIA2_INSECURE` по умолчанию `false`, и
`insecure=1` вообще не добавляется в выдаваемые ссылки.

Включайте `true` только временно (например, сертификат ещё не выпущен для
свежего домена). Пока `true` включён, клиент пропускает проверку
TLS-сертификата; это не ослабляет секрет авторизации ключа, но слепой on-path
атакующий может видеть и прощупывать handshake, хотя не может расшифровать
данные QUIC-приложения или аутентифицироваться без валидного секрета ключа.

## Истечение ключей и пробный доступ

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `KEY_EXPIRY_CHECK_INTERVAL` | Нет | `1800` | Как часто (сек) проверять истекающие/истёкшие ключи (0–86400). Эта же задача раз в сутки чистит старое: доставки рассылок, завершённых более 90 дней назад, и relay-пары в финальном состоянии старше 30 дней (`services/retention.py`); `0` выключает и это. |
| `KEY_EXPIRY_NOTIFY_DAYS` | Нет | _(пусто)_ | Дни до истечения для уведомления пользователя, через запятую (каждое 1–3650). Например: `7,3,1`. |
| `KEY_MAX_TRIAL_DAYS` | Нет | `365` | Максимальная длительность (дней) пробных VPN-ключей (1–3650). |

> **Флоу пробного доступа.** Одобренный пользователь без активного ключа может запросить временный *пробный* ключ; суперадмин или модератор одобряет/отклоняет запрос из админ-панели, а выданный ключ ограничен `KEY_MAX_TRIAL_DAYS`. Право на пробный доступ отслеживается по пользователю (`users.trial_quota_reset_at`), чтобы пробники нельзя было фармить; запросы хранятся в таблице `trial_key_requests`.

## All-in-one подписка

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `SUBSCRIPTION_ENABLED` | Нет | `false` | Включает all-in-one подписки: одна родительская запись (`key_bundles`) владеет несколькими VPN-ключами, чтобы один sub-URL отдавал сразу все протоколы. Пока `false`, сервис подписок отказывает в любой операции, **а** HTTP-эндпоинт подписки отвечает `404` на любой запрос. |
| `SUBSCRIPTION_BIND_HOST` | Нет | `127.0.0.1` | Loopback-хост, на котором слушает отдельный процесс подписки. Внутри — обычный HTTP, поэтому адрес обязан быть loopback. |
| `SUBSCRIPTION_BIND_PORT` | Нет | `8445` | Loopback-порт этого процесса. Сознательно не `8443`: он уже занят дважды (`XRAY_XHTTP_PORT` на loopback и `MTPROTO_PORT` наружу). |
| `SUBSCRIPTION_PUBLIC_PORT` | Нет | `0` | Публичный HTTPS-порт того же процесса (TLS терминирует сам aiohttp — reverse-proxy в стеке нет). Пусто или `0` выключает публичный слушатель. Если порт задан, **обе** TLS-переменные ниже обязательны: без них процесс fail-closes и не стартует. Порт в UFW открывает деплой (`scripts/vpn-bot-ufw-apply`, модуль `subscription`). |
| `SUBSCRIPTION_TLS_CERT` | Нет | *(пусто)* | PEM-цепочка сертификата для `SUBSCRIPTION_PUBLIC_PORT`. Групп-читаемая копия уже выпущенного Let's Encrypt-сертификата, владелец `root:vpn-bot`. |
| `SUBSCRIPTION_TLS_KEY` | Нет | *(пусто)* | PEM-ключ к этому сертификату, права `0640`, группа `vpn-bot` — процесс читает его непривилегированным пользователем `vpn-bot`. |
| `SUBSCRIPTION_UPDATE_INTERVAL_HOURS` | Нет | `12` | Значение заголовка `Profile-Update-Interval` в часах (1–168). |
| `SUBSCRIPTION_RATE_LIMIT_SECONDS` | Нет | `5` | Окно throttling для `GET /sub/{token}` в секундах; `0` отключает throttling (0–3600). |
| `SUBSCRIPTION_RATE_LIMIT_BURST` | Нет | `5` | Сколько запросов один клиент может сделать внутри этого окна, прежде чем эндпоинт ответит `429` + `Retry-After` (1–100). Клиент — это **адрес** пира, поэтому все устройства за одним NAT делят бакет: при burst `1` два телефона, обновляющие подписку одновременно, глушат друг друга. |
| `SUBSCRIPTION_HUB_MISS_PER_MINUTE` | Нет | `60` | Запросы через hub (режим фолбэка) лимитируются по токену, поэтому это потолок для токенов, которые ни во что не разрешаются: столько промахов в минуту через все hub-ы вместе (0–6000; `0` — без бюджета). Сверх него токен, который эндпоинт ещё не отдавал с момента старта, получает `429` до поиска; отданные токены продолжают работать. Только при `SUBSCRIPTION_RATE_LIMIT_SECONDS` > 0. См. [subscription.ru.md](subscription.ru.md). |
| `SUBSCRIPTION_LOCK_PATH` | Нет | `/run/vpn-bot-subscription/subscription.lock` | Файл single-instance-локи процесса подписки (свой, не ботовский). |

Сам эндпоинт — **отдельный процесс** (`python -m subscription_server`, юнит
`deploy/vpn-bot-subscription.service`): открывает `vpn.db` только на чтение и
продолжает отдавать подписки, пока бот лежит — см. [docs/subscription.ru.md](subscription.ru.md).

Бандл бывает **двух видов** — вид выбирается при создании и хранится в
`key_bundles.kind`. Пользователь сменить его не может; сменить вид можно только
админским приведением (см. [docs/subscription.ru.md](subscription.ru.md#приведение-существующих-подписок)):

- **базовый** (`basic`) — VLESS (TCP) и Hysteria2;
- **расширенный** (`extended`) — VLESS (TCP), каждый профиль VLESS (HTTP)
  (`base`, `multi`, `antisib`) и Hysteria2. Все бандлы, созданные до появления
  вида, — `extended`, то есть ровно то, чем они и были.

Каждый вид дополнительно получает **копию каждого участника через каждый relay**,
который включён и «в подписках» (basic: +2 ключа на relay, extended: +5), группами по
relay, см. [Relay](#relay). Вид
задаёт и правила названий в подписке — см.
[docs/subscription.ru.md](subscription.ru.md#два-вида-all-in-one).

Бандл провижнит **по одному дочернему ключу на каждого включённого участника**
через тот же путь создания, что и одиночный ключ, поэтому дети сохраняют обычные
метки `xray_tcp_*` / `xray_http_*` / `hy2_*` и остаются видимы для reconcile и
детекта аномалий. AWG исключён (конфиги WireGuard не
едут в base64-подписку), прокси SOCKS5/MTProto — тоже (это отдельная сущность).
Всем детям бандла ставится один и тот же `expires_at`, чтобы они истекали
вместе.

**Алерт аномалии по ребёнку бандла называет бандл.** Детект не менялся — он
по-прежнему сэмплит по дочерним ключам через их email-метки, — но админу
приходит алерт с id и отображаемой меткой бандла, а не с внутренней меткой
ребёнка, которую пользователь никогда не видел. Дети **одного** бандла,
перешедшие порог в одном окне, сворачиваются в **один** алерт с объединённой
IP-картиной, например `бандл #7 · затронуто 3 ключа (VLESS TCP, VLESS HTTP,
HYSTERIA2) · 7 уник. сетей за последние 60 мин`. Это не только про уменьшение
шума: расшаренный sub-URL зажигает сразу несколько протоколов одним и тем же
набором IP, поэтому свёрнутый алерт прямо формулирует признак шаринга вместо
того, чтобы размазать его по алерту на протокол. Алерты по одиночным ключам не
изменились.

Политика частичного провижна: протокол, **выключенный** (флагом в `.env` или
админским тумблером модуля), пропускается молча, а фактический состав пишется в
audit-лог; протокол, **включённый, но degraded**, прерывает создание целиком —
бандл, в котором молча нет протокола, дефектен навсегда, а прерванное создание
пользователь просто повторит.

`SUBSCRIPTION_ENABLED` гейтит и **UI бота**: пока он `false`, в «Создать ключ»
нет опции all-in-one, в «Мои ключи» не показываются бандлы, а callback `bundle:*`
отклоняется. У sub-URL, который показывает бот, **нет своей переменной для
host** — это `HYSTERIA2_SNI` (с откатом на `HYSTERIA2_HOST`) плюс
`SUBSCRIPTION_PUBLIC_PORT`, потому что эндпоинт терминирует TLS копией
сертификата этого же домена. При `SUBSCRIPTION_PUBLIC_PORT=0` эндпоинт доступен
только по loopback, и экран конфига честно об этом сообщает вместо нерабочей
ссылки. Оба процесса читают `.env` при старте, поэтому переключение флага
требует `systemctl restart vpn-bot-subscription vpn-bot`.

## Relay

L4-relay (VPS, который делает DNAT TCP+UDP/443 на этот сервер) даёт второй путь
подключения. Relay-ключ — обычный ключ на тех же самых inbound'ах: свой
uuid/secret/метка с обычным префиксом `xray_tcp_*` / `xray_http_*` / `hy2_*`, но
ссылка указывает на host relay, а не на основной хост. Топология, DNS и
ограничения — в [docs/relay.ru.md](relay.ru.md).

**Relay управляются в админ-панели, а не здесь** (🛡 Админ-панель → 🧩 Протоколы и маршрутизация → 🛰 Relay — один экран;
хранятся в таблице `relays`): имя, хост для ссылок, source IPs, метка в названии ключа, вкл/выкл,
«в подписках», «👁 в базовых» (и у основного сервера — хранится в БД, переменной `.env` для него
нет), агент relay, несколько relay сразу. См.
[docs/relay.ru.md](relay.ru.md#управление-relay-в-админ-панели).

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `RELAY_HEALTH_INTERVAL` | Нет | `300` | Секунды между пробами relay (TCP-connect + TLS-handshake с проверкой сертификата к `<host relay>:XRAY_PUBLIC_PORT`, SNI = `XRAY_SNI`, для каждого включённого relay, плюс `status` агента по SSH у relay с агентом); `0` выключает монитор (0–86400). Один вердикт на relay (🟢 / 🟡 агент / 🔴 трафик): админам — одно сообщение на смену состояния, никогда два. |
| `HOST_CHECK_INTERVAL` | Нет | `300` | Секунды между чтениями `/var/lib/vpn-bot-host-check/last.json` — вердикта проверки инвариантов хоста (`vpn-bot-host-check.timer` через 5 минут после загрузки и раз в сутки, плюс каждый деплой). Суперадминам приходит алерт, когда строка становится BEATEN или MISMATCH, когда появляется новый LATENT, и один раз, когда последний BEATEN/MISMATCH ушёл, — без повторов по той же строке ([host-state.ru.md](host-state.ru.md#эффективное-состояние)); `0` выключает алерты (0–86400). Только основной сервер: на relay бота нет. |
| `IP_DRIFT_CHECK_INTERVAL` | Нет | `600` | Секунды между проверками адреса основного сервера ([ip-change.ru.md](ip-change.ru.md#детектор-смены-адреса)): IPv4 на WAN-интерфейсе (устройство маршрута по умолчанию) и egress (`/cdn-cgi/trace` Cloudflare) против адреса, сохранённого в базе (`schema_meta` `ip_expected_ipv4`). Проверяется и при старте. Расхождение — алерт каждому суперадмину ОДИН раз на пару (ожидаемый, новый) с кнопкой «🌐 Запустить смену IP»; `0` выключает; иначе 60–86400 (1–59 поднимается до 60 с WARNING). Только основной сервер. | `600` |
| `SSH_PORT` | Нет | `54321` | Порт, на котором слушает ssh, на основном сервере и на relay ([host-state.ru.md](host-state.ru.md#ssh-порт)). Деплой рендерит из него `ListenStream=` у `ssh.socket` и drop-in `Port` в `sshd_config.d`; изменение — переезд в две фазы: сначала оба порта (UFW открывает новый), старый закрывается только после доказательства, что новый работает снаружи (подключение извне в журнале sshd, «Подтвердить» под сообщением бота, на relay — проба с main). `ALLOW_SSH_CHANGE` не нужен. 1–65535, не TCP-порт сервиса роли (деплой откажет). Бот только сообщает о переезде. |
| `SERVER_FLAG_EMOJI` | Нет | `🇫🇮` | Добавляется к названию (`#fragment`) каждого одиночного ключа и участников базовой подписки: `<label>_[<метка relay>]<флаг>`. Только отображение — email-метка не меняется. Непустой, без управляющих символов, не длиннее 16 символов. |
| `RELAY_ENABLED`, `RELAY_NAME`, `RELAY_HOST`, `RELAY_SOURCE_IPS` | Нет | — | **Устаревшие — не читаются и даже не разбираются.** Relay живут в таблице `relays` (одна из прошлых версий один раз перенесла описанный ими relay). Оставшееся значение не может остановить бота; при старте он пишет один WARNING, а самопроверка мастера показывает жёлтый пункт `legacy_env`, пока строки не удалят ([relay.ru.md](relay.ru.md#устаревшие-relay_-в-env)). |

**Отдельной настройки порта relay нет.** Relay форвардит 1:1, поэтому порт в
relay-ссылке — публичный порт протокола: `XRAY_PUBLIC_PORT` для VLESS (TCP и
все профили XHTTP — они делят :443 vless-in), `HYSTERIA2_PORT` для Hysteria2.
Всё остальное в ссылке — REALITY `sni`/`pbk`/`sid`/`spx`/`fp`, `flow`,
`path`/`mode`/`extra` XHTTP, `sni` Hysteria2 — совпадает с прямым ключом.

**Названия ключей.** Название в любой ссылке собирает одна функция
(`services.key_naming.key_display_name`):

| Где | Название |
|---|---|
| Одиночный ключ (экран конфига, QR, мастер создания) | `<label>_[<метка relay>]<SERVER_FLAG_EMOJI>` — `xray_tcp_ab12c_🇫🇮`, `hy2_x7k2p_🇷🇺➜🇫🇮` (метка relay `🇷🇺➜`) |
| Базовая подписка | так же, как у одиночного ключа; у Hysteria2 в конце ещё `(alt.)` — `hy2_x7k2p_🇫🇮(alt.)`, `hy2_x7k2p_🇷🇺➜🇫🇮(alt.)` |
| Расширенная подписка | `<label>_[<метка relay>]<кружок>` — `xray_http_multi_ab12c_🇷🇺➜🟠` (без флага) |

## Рассылки

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `SCHEDULED_ANNOUNCEMENTS_INTERVAL` | Нет | `60` | Как часто (сек) фоновый цикл доставляет запланированные рассылки (0–86400). `0` отключает цикл; рассылки можно запланировать, доставка произойдёт после перезапуска. |

## Офсайтовый зашифрованный бэкап

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `OFFSITE_BACKUP_ENCRYPTION_KEY` | Нет | _(отключён)_ | 🔒 Fernet-ключ для шифрования офсайтовых бэкапов БД. Сгенерировать: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Пусто — офсайт-бэкапы отключены. |
| `OFFSITE_BACKUP_INTERVAL` | Нет | `604800` | Интервал (сек) между загрузками бэкапов (0 = отключено). По умолчанию 7 дней. |
| `OFFSITE_BACKUP_INCLUDE_CONFIGS` | Нет | `true` | Дополнительно отправлять зашифрованный **бандл восстановления** (`.env` + конфиги Xray/AWG/Hysteria2/MTProto/WARP) рядом с бэкапом БД, чтобы поднять сервис на чистом сервере. Шифруется тем же ключом; файл `vpnbot_recovery_*.tar.gz.enc`. |
| `OFFSITE_BACKUP_ENV_PATH` | Нет | _(авто)_ | 🔒 Путь к `.env`, попадающему в бандл восстановления. Пусто — автоопределение `.env`, загруженного при старте. |
| `OFFSITE_BACKUP_INCLUDE_SYSTEM` | Нет | `true` | Дополнительно отправлять третий зашифрованный **системный бандл** — состояние хоста, которого нет ни в БД, ни в бандле восстановления: `/root/.acme.sh` (TLS-сертификаты + токен DNS-API), весь `/etc/systemd` (юниты *вместе с симлинками включения в `*.wants/`*, drop-in'ы journald/networkd), сайт-приманка REALITY (`/var/www`), конфиги nginx/dante/sysctl/ufw/fail2ban, `/etc/ssh` (только публичная часть), crontab'ы и `/etc/cron.d`, `/etc/logrotate.d`, `/etc/sudoers.d`, netplan. Шифруется тем же ключом; файл `vpnbot_system_*.tar.gz.enc`. Обращаться с ним как с секретом первого класса. |
| `OFFSITE_BACKUP_INCLUDE_FULL` | Нет | `true` | Дополнительно снимать и отправлять **полный снимок** (`vpnbot_full_*.tar.gz.enc`) каждые `OFFSITE_BACKUP_INTERVAL`: единственный артефакт, из которого «♻️ Восстановление» поднимает сервер, — БД (консистентный снимок), `.env`, конфиги протоколов, nginx и сайт-приманка, сертификат и ACME-аккаунт, ключ TOTP, SSH-ключ relay, токен Cloudflare, WARP, маркеры, список протоколов ([backup-restore.ru.md](backup-restore.ru.md)). Снимает root через режим мастера `backup` (только чтение); тот же ключ. |
| `OFFSITE_BACKUP_SYSTEM_PATHS` | Нет | _(встроенный список)_ | Абсолютные пути через запятую, образующие системный бандл. Задание переменной **заменяет** встроенный список — чтобы добавить, используйте `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS`. Каталоги обходятся рекурсивно (симлинки пишутся как цели, не разыменовываются). Для встроенного списка переменную **не задавайте**: явно пустая `OFFSITE_BACKUP_SYSTEM_PATHS=` опустошает список, и без путей системный бандл не отправляется. |
| `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` | Нет | _(пусто)_ | Абсолютные пути через запятую, **добавляемые** к системному бандлу. Здесь место хост-специфичному состоянию — например, корню сайта-приманки REALITY (`DECOY_ROOT`), если он лежит **вне** `/var/www` (обычный `/var/www/<site>` уже во встроенном списке: отличающаяся хоть на байт приманка ломает selfsteal, поэтому её не оставляют на необязательную переменную). |
| `OFFSITE_BACKUP_SYSTEM_EXCLUDE` | Нет | _(встроенный список)_ | `fnmatch`-шаблоны через запятую для записей, которые обход **не** берёт в системный бандл. Сравниваются с **полным путём** записи (`*` захватывает и `/`), симлинки тоже. Шаблон должен быть абсолютным или начинаться с `*`, иначе бот не стартует. Задание переменной **заменяет** встроенный список (`DEFAULT_OFFSITE_SYSTEM_EXCLUDE`: копии конфигов `*.bak*`, `dnsapi/`, `deploy/`, `notify/` из acme.sh); пусто — встроенный список. Совпавшие записи всё равно перечислены в `MANIFEST.json` как `excluded_by_policy`. Приватные host-ключи SSH исключены в любом случае — эта политика не настраивается. Чтобы отключить встроенный список, задайте шаблон, который ничему не соответствует, например `/nonexistent/*`. |
| `OFFSITE_BACKUP_SYSTEM_EXCLUDE_EXTRA` | Нет | _(пусто)_ | Шаблоны через запятую, **добавляемые** к действующему списку исключений. Синтаксис и правила — как у `OFFSITE_BACKUP_SYSTEM_EXCLUDE`. |

## Обнаружение аномалий

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `ANOMALY_CHECK_INTERVAL` | Нет | `300` | Как часто (сек) запускать сканирование аномалий (0–86400). |
| `ANOMALY_WINDOW_SECONDS` | Нет | `3600` | Окно наблюдения за трафиком в секундах (60–86400). |
| `ANOMALY_MIN_UNIQUE_IPS` | Нет | `3` | **Устарело.** Используется только как значение по умолчанию для `ANOMALY_UNIQUE_NETS`; детектор больше не считает «сырые» IP (1–1000). |
| `ANOMALY_UNIQUE_NETS` | Нет | `ANOMALY_MIN_UNIQUE_IPS` | Порог алерта в **уникальных сетях** на ключ за окно (1–1000). Каждый source IP приводится к своей ASN (по локальной базе iptoasn в `IP2ASN_DB_PATH`, по умолчанию `/opt/vpn-service/data/ip2asn-v4.tsv`) или, если ASN неизвестна, к `/24`. Подсчёт сетей вместо «сырых» IP исключает ложные срабатывания от ротации IP оператора и переключений мобильный↔Wi-Fi одного легального пользователя. Базу обновляет `deploy/vpn-bot-ip2asn.timer`. |
| `IP2ASN_DB_PATH` | Нет | `/opt/vpn-service/data/ip2asn-v4.tsv` | Таблица iptoasn IPv4, по которой детектор аномалий группирует source IP (её же читает определение страны в fallback). Читается через settings; `deploy/vpn-bot-ip2asn.timer` пишет файл туда же. Значение с управляющими символами заменяется на путь по умолчанию с WARNING — не фатально: без таблицы детектор группирует по `/24`. |
| `ANOMALY_AUTO_REVOKE` | Нет | `false` | Автоматически отзывать помеченные ключи без подтверждения администратора. Для AWG/Xray (детекция по IP) авто-отзыв срабатывает только при `ANOMALY_CONCURRENT_WINDOW_SECONDS > 0` — см. примечание ниже. |
| `ANOMALY_COOLDOWN_SECONDS` | Нет | `7200` | Cooldown перед повторным флагом того же ключа (0–86400). |
| `ANOMALY_CONCURRENT_WINDOW_SECONDS` | Нет | `600` | Окно для обнаружения одновременных соединений (0–86400). |
| `ANOMALY_HYSTERIA2_MAX_CONN` | Нет | `0` | Флаг для Hysteria2-ключа с >= стольким числом одновременных соединений (через Traffic Stats API `/online`). `0` отключает проверку hy2; требует `HYSTERIA2_STATS_SECRET`. |

> **Трафик через relay слеп для IP-сигнала.** Подключения через relay приходят с
> egress-адреса relay (L4 DNAT без PROXY protocol), поэтому source IPs всех relay из
> админ-панели (включая выключенные, перечитываются каждый цикл детекции) не
> учитываются вовсе — ни IP, ни его сеть/ASN. Inbound общий,
> так что это снимает IP-контроль с **любого** ключа, которым пользуются через
> relay, включая прямые. Счётчик `/online` у Hysteria2 не затронут. Подробности:
> [docs/relay.ru.md](relay.ru.md#ограничения).

> **Условие авто-отзыва.** За полное окно наблюдения один роумящий/мобильный
> пользователь закономерно накапливает много IP, поэтому отзыв только по этому
> сигналу задевал бы легитимных пользователей. Поэтому для AWG/Xray
> `ANOMALY_AUTO_REVOKE=true` отзывает только при
> `ANOMALY_CONCURRENT_WINDOW_SECONDS > 0` (нужен сигнал одновременности); при
> нулевом окне детектор работает в режиме только-оповещения и пишет предупреждение
> при старте. Hysteria2 использует изначально «одновременный» счётчик `/online`,
> поэтому его авто-отзыв следует `ANOMALY_AUTO_REVOKE` напрямую, независимо от
> настройки concurrent-окна.

## WARP-сокрытие исходящего IP

Операционные детали — в [`warp.ru.md`](warp.ru.md). По умолчанию пути совпадают с шаблоном
sudoers. Смена `WARP_CONFIG_PATH` или `WARP_INTERFACE` требует согласованного обновления
`/etc/sudoers.d/vpn-bot` и скриптов `vpn-bot-warp-*`; рассогласование вызывает молчаливые сбои
sudo. Меняйте, только если понимаете, что делаете.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `WARP_CONFIG_PATH` | `/etc/amnezia/out-warp.conf` | Путь установленного конфига туннеля |
| `WARP_INTERFACE` | `out-warp` | Имя интерфейса AmneziaWG |
| `WARP_INSTALL_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-install` | Хелпер установки конфига |
| `WARP_IFACE_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-iface` | Хелпер up/down интерфейса |
| `WARP_ROUTES_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-routes` | Хелпер add/del маршрутов |
| `WARP_STATUS_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-status` | Хелпер `awg show` |
| `WARP_HELPER_STAGING_DIR` | `/run/vpn-bot/warp` | Приватный каталог для staged-загрузок |
| `WARP_PING_TARGET` | `162.159.140.245` | ICMP-цель, которую health-монитор пингует для определения up/down туннеля. По умолчанию — Cloudflare anycast, присутствующий в типичных `AllowedIPs` WARP. Переопределите, если ваш `AllowedIPs` его не покрывает, иначе монитор даст ложные провалы. |
| `WARP_MONITOR_OBSERVER_MODE` | `true` | Когда `true` (по умолчанию), health-монитор только **наблюдает** за туннелем (пробы, состояние в БД, уведомления админам) и никогда не трогает интерфейс/маршруты — ими владеет systemd (`awg-quick@out-warp` + `warp-routes.service`). `false` — вернуть устаревшую модель, где бот сам поднимает/опускает интерфейс и управляет маршрутами. |
| `WARP_MONITOR_FAIL_WINDOW_SECONDS` | `60` | Сколько секунд **подряд** не должно быть ответа, прежде чем монитор объявит туннель упавшим (и уведомит админов). Один успешный пинг сбрасывает окно. |
| `WARP_MONITOR_RECOVER_WINDOW_SECONDS` | `60` | Сколько секунд **подряд** успешных проб до объявления туннеля восстановленным. Один провал сбрасывает окно. |
| `WARP_MONITOR_INTERVAL_SECONDS` | `10` | Интервал пинга при нормальной работе. |
| `WARP_MONITOR_FAST_INTERVAL_SECONDS` | `3` | Учащённый интервал пинга, как только проба осталась без ответа. |
| `WARP_SPLIT_LIST_PATH` | `/etc/vpn-bot/warp-split.list` | Путь к списку selective-split префиксов. Бот читает файл напрямую (0644); запись только через `WARP_SPLIT_APPLY_HELPER_PATH`. Меняйте, только если переносите файл — обновите sudo-грант. |
| `WARP_SPLIT_APPLY_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-split-apply` | Привилегированный хелпер: валидирует, атомарно пишет split-список и перезапускает `vpn-bot-warp-split`. root:root 0755 с грантом `NOPASSWD`. |
| `WARP_SPLIT_STATE_HELPER_PATH` | `/usr/local/sbin/vpn-bot-warp-split-state` | Привилегированный on/off/restart/status хелпер для split-**маршрутизации** (таблица T). Кнопки Вкл/Выкл/Перезапуск вызывают его для снятия/применения per-prefix маршрутов `dev out-warp` и записи маркера — он не трогает `awg-quick@out-warp`. root:root 0755 с pinned-verb грантами `NOPASSWD`. |
| `WARP_SPLIT_DISABLED_MARKER_PATH` | `/etc/vpn-bot/warp-split.disabled` | Root-owned (0644) маркер «выключено». Когда присутствует, `vpn-bot-warp-split` реконсайлит таблицу T в пусто на каждом boot-apply, поэтому «выключено» переживает перезагрузку. Бот читает напрямую; пишет только state-хелпер. |
| `WARP_PROXY_EGRESS_ENABLED` | `false` | Заворачивать в WARP-туннель и ЛОКАЛЬНЫЙ egress прокси (Dante/Xray/MTProto). Когда `true`, генератор конфига Xray привязывает source egress у freedom-outbound к IP туннеля (`sendThrough` = `[Interface] Address`), и его трафик заворачивается через `vpn-bot-warp-routes`. По умолчанию выключено; включать только в рамках ручного runbook'а [WARP proxy egress](warp.ru.md#warp-proxy-egress-маскировка-исходящего-ip-прокси). Легаси-алиас: `WARP_PROXY_EGRESS`. |
| `WARP_SPLIT_FEEDS_INTERVAL_SEC` | `0` | Период автообновления источников префиксов, в секундах. **`0` (по умолчанию) полностью выключает планировщик** — подсистема источников работает только по кнопке «Обновить сейчас». Поставь, например, `21600` (6 ч), чтобы включить. См. [источники префиксов](warp.ru.md#источники-префиксов-автообновление-списка). |
| `WARP_SPLIT_FEED_TIMEOUT_SEC` | `20` | Полный HTTP-таймаут одной загрузки (5–300). Таймаут — это ошибка загрузки: берётся последний удачный кэш, итоговый список не меняется. |
| `WARP_SPLIT_FEED_MAX_BYTES` | `2000000` | Ограничение на размер тела ответа. Проверяется по `Content-Length`, если он есть, и повторно по ходу чтения потока — сломанный или враждебный эндпоинт не заставит бот буферизовать безразмерный ответ. |
| `WARP_SPLIT_FEED_CACHE_DIR` | `/var/lib/vpn-bot/warp-feeds` | Куда складывается последнее успешно распарсенное тело каждого источника (каталог 0700, файлы 0600). Именно этот кэш делает неудачное обновление безвредным: без него мёртвый upstream укоротил бы маршрутизируемый список. |
| `WARP_SPLIT_FEEDS_MODE` | `review` | Что прогону **позволено делать** — в отличие от того, как часто он случается: `off` (не применяет ничего), `review` (любое изменение, включая прошедшее все пороги, уходит админам карточкой и применяется только руками), `auto` (применяет прошедшее проверки ниже, остальное — в ту же карточку). `off` отключает применение при любом интервале; интервал `0` отключает прогон при любом режиме. См. [поднадзорное обновление](warp.ru.md#поднадзорное-обновление-review-и-auto). |
| `WARP_SPLIT_MAX_SHRINK_PCT` | `20` | Источник, потерявший больше этой доли своего **адресного** покрытия (относительно последнего фактически применённого состояния), удерживается до подтверждения. Работает и для subtract-источников, причём там направление зеркально: усохший вычитаемый вычитает меньше, значит в туннель попадёт *больше* чужого адресного пространства. |
| `WARP_SPLIT_MAX_GROWTH_PCT` | `50` | Рост **адресного** покрытия итогового списка относительно последнего применённого состояния, выше которого изменение удерживается до подтверждения. Значения больше 100 законны (включение второго источника может больше чем удвоить список). |
| `WARP_SPLIT_CONFIRM_STREAK` | `2` | Только для `auto`: сколько прогонов подряд должны дать *один и тот же* результат, прежде чем он применится. Защита от разовой битой публикации, которую провайдер починит через час. Чистая переагрегация (покрытие то же, число префиксов другое) от подтверждения освобождена. |
| `WARP_SPLIT_FEED_STALE_AFTER_SEC` | `259200` | Источник, чья последняя удачная загрузка старше этого срока, делает всё состояние «неполным»: кандидат уходит в очередь на подтверждение, а не применяется по копии, которую никто не смог подтвердить. По умолчанию 3 суток. |
| `WARP_SPLIT_ALERT_COOLDOWN_SEC` | `3600` | Минимальный промежуток между двумя одинаковыми уведомлениями об одном источнике. Журнал дедупликации живёт **в памяти**, поэтому перезапуск бота может повторить одно сообщение; на карточки подтверждения cooldown не распространяется. |
| `WARP_SPLIT_FEED_FAIL_STREAK` | `3` | Сколько неудачных загрузок подряд по одному источнику, прежде чем сказать админам. Один таймаут — шум (merge берёт кэш), три прогона подряд — источник встал. |
| `WARP_SPLIT_MAX_PREFIXES` | `1500` | Жёсткий потолок размера итогового списка. Превышение = отказ **целиком** + алерт, никакого частичного применения. Важно потому, что вычитание фрагментирует префиксы (`goog − cloud` превращает 99 префиксов в 262). |
| `WARP_SPLIT_MIN_PREFIXLEN` | `8` | Самая короткая допустимая маска. Всё шире (`/7`, `0.0.0.0/0`, …) отвергается: это гораздо вероятнее опечатка, чем намерение, и завернуло бы в туннель заметную долю интернета. |

## Legacy / совместимость

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `DEFAULT_PROXY_TYPE` | Нет | _(пусто)_ | Legacy proxy entry type (только внутреннее использование; не управляет пользовательским proxy-flow). |
| `DEFAULT_PROXY_HOST` | Нет | _(пусто)_ | Legacy proxy host. |
| `DEFAULT_PROXY_PORT` | Нет | _(пусто)_ | Legacy proxy port. |
| `DEFAULT_PROXY_LOGIN` | Нет | _(пусто)_ | Legacy proxy login. |
| `DEFAULT_PROXY_PASSWORD` | Нет | _(пусто)_ | 🔒 Legacy proxy password. |
| `DEFAULT_PROXY_NOTE` | Нет | _(пусто)_ | Legacy proxy note. |

## Примечания

- Если `XRAY_INBOUND_TAG` пустой, адаптер использует первый inbound с `settings.clients`.
- Если `XRAY_MANAGE_SHORT_IDS=false`, необходимо указать `XRAY_SHORT_ID`.
- `XRAY_APPLY_MODE=api` — режим apply по умолчанию (root; добавляет/удаляет ключи без перезапуска Xray, соединения не обрываются). `restart`/`reload` — только в non-root privilege-helper модели; helper игнорирует `api`/`reload` и всегда перезапускает Xray.
- `XRAY_APPLY_MODE=api` несовместим с `PRIVILEGE_HELPERS_ENABLED=true`. При включённых хелперах бот применяет изменения через `vpn-bot-xray-apply`, который всегда вызывает `systemctl restart xray`, игнорируя `XRAY_APPLY_MODE`. Используйте `restart`; `reload` и `api` хелпером не поддерживаются. См. [Развёртывание → Xray API Mode](deployment.ru.md#xray-api-mode).
- `SQLITE_SYNCHRONOUS=FULL` — более безопасный дефолт для этой control-plane базы. `NORMAL` быстрее, но может потерять последние зафиксированные транзакции при сбое ОС/питания, когда состояние VPN-backend уже изменилось.
- `AWG_CLIENT_DNS` поддерживается только как legacy-alias; для новых развёртываний используйте `AWG_DNS`.
- `AWG_ENDPOINT_HOST` и `AWG_ENDPOINT_PORT` должны указывать на публичный AWG endpoint клиентов.
- `SOCKS5_ENABLED=true` требует `SOCKS5_HOST`, `SOCKS5_PORT` и безопасного `SOCKS5_LOGIN_PREFIX`. Dante должен быть уже установлен и слушать порт; бот только создаёт/блокирует/удаляет управляемых Linux-пользователей с этим префиксом.
- `MTPROTO_ENABLED=true` требует `MTPROTO_HOST`. `MTPROTO_MODE=static` также требует `MTPROTO_SECRET`.
- `MTPROTO_MODE=static` — режим совместимости: бот показывает общий секрет и может только деактивировать запись в SQLite. Настоящий per-user server-side revoke невозможен без ротации общего секрета.
- `MTPROTO_MODE=managed` создаёт уникальный секрет для каждого пользователя. Полная операционная модель — в [Прокси-бэкенды → MTProto managed mode](proxy.ru.md).
- `MTPROTO_SECRET`, пароли SOCKS5 и реальные production-endpoints с credentials никогда не должны попадать в репозиторий. В `.env.example` секреты прокси намеренно пустые.
- `DEFAULT_PROXY_*` — legacy-хранилище для совместимости, не управляет новым пользовательским proxy access flow.
