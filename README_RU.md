# VPN Telegram Bot

Telegram-бот для управления доступом к self-hosted VPN на Ubuntu VDS. Бот управляет
пользователями, одобрением заявок, ключами Xray VLESS Reality, ключами AmneziaWG,
ключами Hysteria2, отзывом/удалением ключей, доступом к прокси SOCKS5 и MTProto, записями
аудита и базовой статистикой трафика — рассчитан на развёртывание на одном сервере без
Docker, Redis, PostgreSQL и тяжёлых ORM.

🇬🇧 English version: [README.md](README.md)

## Скриншоты

| Панель администратора | Выдача ключа |
|---|---|
| ![Панель администратора](docs/images/admin-panel.png) | ![Выдача ключа](docs/images/key-issue.png) |

| Раздел «Прокси» | WARP-туннель |
|---|---|
| ![Раздел Прокси](docs/images/proxy-section.png) | ![WARP-туннель](docs/images/warp-panel.png) |

> Скриншоты лежат в [`docs/images/`](docs/images/README.md).

## Содержание

- [Быстрый старт](#быстрый-старт)
- [Возможности](#возможности)
- [Архитектура](#архитектура)
- [Стек и требования](#стек-и-требования)
- [Структура репозитория](#структура-репозитория)
- [Предупреждение о безопасности](#предупреждение-о-безопасности)
- [Конфигурация](#конфигурация)
- [Развёртывание](#развёртывание)
- [Политика жизненного цикла доступа](#политика-жизненного-цикла-доступа)
- [Backend Degraded Mode](#backend-degraded-mode)
- [Разработка](#разработка)
- [База данных](#база-данных)
- [Документация](#документация)
- [Статус проекта](#статус-проекта)
- [Лицензия](#лицензия)

## Быстрый старт

### Установка на чистый сервер Ubuntu 24.04 (одна команда)

Скачайте установщик и контрольную сумму из последнего релиза, проверьте, запустите — и
продолжайте в Telegram:

```bash
curl -fsSLO https://github.com/Egor051/vpnbot/releases/latest/download/install.sh && curl -fsSLO https://github.com/Egor051/vpnbot/releases/latest/download/SHA256SUMS && sha256sum -c --ignore-missing SHA256SUMS && sudo bash install.sh
```

Он спрашивает режим и токен бота, ставит бота с последнего release-тега, проверяет, что тот
действительно поднялся, и печатает одноразовую ссылку (и QR), которая делает суперадмином
**вас** — искать свой Telegram ID не нужно, `ADMIN_IDS` остаётся пустым. Повторный запуск чинит
установку, не трогая `.env` и базу; `--reclaim` выпускает новую ссылку. Никогда не запускайте
`curl … | bash` с ветки. Подробности: **[docs/install.ru.md](docs/install.ru.md)**.

### Ознакомительный запуск из checkout

Минимальный запуск для ознакомления (для старта обязателен только `BOT_TOKEN`; при пустом
`ADMIN_IDS` используйте ссылку claim из установщика):

```bash
git clone https://github.com/Egor051/vpnbot.git
cd vpnbot
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r constraints-hashed.txt
cp .env.example .env
# Отредактируйте .env: задайте BOT_TOKEN (из BotFather) и ADMIN_IDS (ваш числовой Telegram ID).
python main.py
```

Бот стартует в режиме личных чатов и сразу принимает администратора(ов). Чтобы реально
выдавать ключи, на сервере также нужен настроенный backend Xray и/или AmneziaWG — см.
[Конфигурация](#конфигурация) и [гайд по развёртыванию](docs/deployment.ru.md). Для production
следуйте разделу [Развёртывание](#развёртывание), а не этому ознакомительному сценарию.

## Возможности

- Регистрация пользователей в Telegram и процесс одобрения доступа.
- Панель администратора: заявки, пользователи, выдача ключей, аудит, статистика, объявления, диагностика backend, модули протоколов и панель WARP.
- Создание ключей Xray VLESS Reality, доставка конфигурации, отзыв, удаление и сверка при запуске.
- Создание ключей AmneziaWG, доставка конфигурации клиента, отзыв, удаление, выделение IP и сверка при запуске.
- Создание ключей Hysteria2 (apernet v2), доставка ссылки, отзыв и удаление **без перезапуска data plane**: отдельный HTTP-эндпоинт `hy2_auth` авторизует handshake'и по живой базе, поэтому отзыв вступает в силу на следующем handshake. По умолчанию выключено — см. [Развёртывание](docs/deployment.ru.md).
- Отдельный раздел «Прокси» в Telegram для автоматической выдачи SOCKS5/Dante и ссылок Telegram MTProto Proxy.
- MTProto поддерживает режим совместимости `static` и режим `managed` с персональными секретами, safe apply и rollback.
- Опциональный модуль WARP-сокрытия исходящего IP: серверный AmneziaWG-туннель (`out-warp`), скрывающий outbound IP сервера для выбранных «приложений-шпионов», с автоматическим health-based fallback. Выключен по умолчанию — см. [WARP](docs/warp.ru.md).
- Режим обслуживания: суперадмин может из админ-панели перевести бота в обслуживание — все, кроме суперадминов, получают баннер обслуживания, а их апдейты отбрасываются; состояние сохраняется (`maintenance_settings`) и переживает рестарт.
- Панель статуса сервера в реальном времени (CPU, диск, сеть, онлайн-клиенты) с опциональным переключателем детального вида.
- Роли: суперадмины (из `ADMIN_IDS`) плюс внутрибот-роль **модератора** для повседневного управления пользователями/заявками — см. [Политику жизненного цикла доступа](#политика-жизненного-цикла-доступа).
- Проверки владельца: пользователи могут просматривать свои конфигурации и статистику; revoke/delete прокси (SOCKS5/MTProto) — только для администраторов, а revoke/delete VPN-ключей (Xray/AWG/Hysteria2) доступны владельцу ключа и администраторам.
- Audit log с рекурсивной маскировкой чувствительных значений.
- Хранилище SQLite, инициализируемое из `db/schema.sql` (базовые таблицы), с версионными миграциями, применяемыми программно при старте, и `db/indexes.sql`, переприменяемым после них; ротируемые локальные логи и развёртывание через systemd.
- Фоновые задачи: проверка истечения ключей, сбор статистики трафика, health-проба backend Hysteria2, обнаружение аномалий, плановые объявления, зашифрованные офсайтовые бэкапы.

## Архитектура

Бот — это единый asyncio-процесс (`main.py`), разбитый на слои: Telegram-хендлеры →
бизнес-сервисы → SQLite-репозитории и адаптеры бэкендов, плюс самодостаточный модуль WARP и
набор фоновых циклов.

```mermaid
flowchart TD
    TG([Telegram]) <--> BOT["bot/ — хендлеры, клавиатуры, FSM, guards, middlewares"]
    BOT --> SVC["services/ — бизнес-логика и права"]
    SVC --> REPO["repositories/ — слой доступа к SQLite"]
    SVC --> ADP["adapters/ — Xray, AWG, Dante, MTProxy, systemctl, shell"]
    REPO --> DB[(SQLite)]
    ADP --> XRAY[Xray VLESS Reality]
    ADP --> AWG[AmneziaWG]
    ADP --> DANTE[Dante SOCKS5]
    ADP --> MT[MTProxy]
    ADP --> HY2[Hysteria2 server + stats API]
    WARP["warp/ — туннель out-warp + health-монитор"] -. опционально .-> AWG
    HY2AUTH["hy2_auth — авторизация handshake Hysteria2<br/>(отдельный процесс)"] --> DB
    SVC -. фоновые циклы:<br/>статистика, истечение ключей, аномалии,<br/>объявления, офсайт-бэкап .-> SVC
```

- `bot/` разбирает апдейты, применяет guards (admin-only действия, только личные чаты) и рисует клавиатуры/FSM-флоу.
- `services/` содержит бизнес-логику (одобрение доступа, жизненный цикл ключей, выдача прокси, health бэкендов и т.д.) и проверки прав.
- `repositories/` — единственный слой, который трогает SQLite; `adapters/` — единственный, который трогает Xray/AWG/Dante/MTProxy/Hysteria2/systemd, в non-root режиме через sudo-хелперы.
- `warp/` — опциональный самодостаточный модуль (туннель, маршруты, split, health-монитор).
- `hy2_auth/` — отдельный процесс (не бот), который авторизует handshake'и Hysteria2 по живой базе через loopback и продолжает работать, пока бот выключен — см. [Hysteria2](docs/hysteria.ru.md).
- В non-root развёртываниях привилегированные операции изолированы за фиксированными sudo-хелперами — см. [Privilege Separation](docs/security/privilege-separation-plan.ru.md).

## Стек и требования

**Стек:** Python 3.12 · aiogram 3 · SQLite (aiosqlite) · python-dotenv · systemd ·
Xray VLESS Reality · AmneziaWG / WireGuard-совместимые инструменты · Hysteria2 (apernet v2).

**Требования:**

- Ubuntu / Linux VDS.
- **Python 3.12** (единственный поддерживаемый runtime; пиннинг зависимостей рассчитан на 3.12.x).
- Токен Telegram-бота из BotFather и ваш числовой admin user ID.
- Для VPN-ключей: установленный на сервере **Xray** (VLESS Reality) и/или **AmneziaWG**.
- Для **Hysteria2**-ключей (опционально): сервер **hysteria** (apernet v2) плюс отдельный эндпоинт авторизации handshake `hy2_auth`. Выключено по умолчанию — см. [Hysteria2](docs/hysteria.ru.md).
- Для прокси-бэкендов (опционально): уже установленные и слушающие **Dante** (SOCKS5) и/или **MTProxy** — бот управляет доступом, а не установкой.

## Структура репозитория

```text
main.py                    # Точка входа бота
init_db.py                 # Инициализация/миграция схемы SQLite
requirements.txt           # Runtime-зависимости (прямые пины)
requirements-dev.txt       # Инструменты разработки и тестов (ruff, mypy, pytest, pip-audit, pip-tools)
constraints-hashed.txt     # Runtime-набор с хэшами: его ставит каждый venv (make update-hashes)
constraints-dev-hashed.txt # Набор для разработки и тестов с хэшами: runtime-набор плюс инструменты
constraints.txt            # Runtime-пины без хэшей, генерируется из constraints-hashed.txt
Makefile                   # Локальные проверки — те же, что в CI (make check, make test-rss, …)
.env.example               # Шаблон переменных окружения
bot/                       # Telegram handlers, keyboards, FSM, форматирование
i18n/                      # Строки интерфейса (ru, en)
services/                  # Бизнес-логика и управление правами доступа
repositories/              # Слой доступа к SQLite
models/                    # DTO и enum, общие для слоёв
db/                        # Подключение и миграции; schema.sql (базовая схема) и indexes.sql
adapters/                  # Адаптеры Xray, AWG, Hysteria2, MTProxy, Dante, Cloudflare DNS, systemctl, shell
warp/                      # Модуль WARP-сокрытия исходящего IP (туннель, маршруты, health-монитор)
hy2_auth/                  # Отдельный процесс: HTTP-эндпоинт авторизации handshake'ов Hysteria2
subscription_server/       # Отдельный процесс: эндпоинт подписки GET /sub/{token}
config/                    # Разбор переменных окружения и валидация (settings.py)
utils/                     # Форматирование, логирование, маскирование секретов, QR, TOTP
deploy/                    # systemd-юниты, sudoers, root-хелперы (deploy/helpers/), nginx, файлы relay и хоста
scripts/                   # install.sh, redeploy.sh → deploy.sh, root-хелперы (vpn-bot-*, wizard/), хелперы WARP
tests/                     # Регрессионные тесты и hardening-тесты (все гоняет CI; deploy.sh — когда вердикта CI нет)
docs/                      # Руководства парами на двух языках (<name>.md + <name>.ru.md)
data/                      # Каталог базы SQLite (/opt/vpn-service/data); git его игнорирует
```

## Предупреждение о безопасности

Проект работает с VPN-ключами и секретами Telegram. Никогда не коммитьте и не публикуйте:

- Файлы `.env`, токены Telegram-бота, приватные/preshared ключи.
- Реальную конфигурацию сервера/клиента Xray Reality или AmneziaWG, полные конфигурации VPN-клиентов.
- Базы данных SQLite или их дампы.
- IP-адреса серверов в сочетании с credentials, доступы SSH/панелей/хостинга.

Используйте `.env.example` только как шаблон. Храните production-конфигурацию на сервере, вне
истории Git. **Рекомендуемая настройка BotFather:** отключите добавление бота в группы — он
рассчитан только на личные чаты; групповые чаты могут раскрыть данные пользователей, действия
администраторов или конфиденциальные сообщения.

## Конфигурация

Скопируйте `.env.example` в `.env` и замените placeholder'ы значениями для вашего сервера. Для
запуска обязателен только `BOT_TOKEN` (`ADMIN_IDS` может быть пустым, если первый суперадмин
забирает бота ссылкой установщика — [docs/install.ru.md](docs/install.ru.md)); заполните
соответствующие поля Xray, AWG или Hysteria2 перед выдачей ключей нужного типа.

| Переменная | Обязательна | Назначение |
|---|---|---|
| `BOT_TOKEN` | **Да** | Токен Telegram Bot API из BotFather. 🔒 |
| `ADMIN_IDS` | Нет (пусто) | Telegram user ID **суперадминов** через запятую. Дополнительные модераторы назначаются в боте суперадмином. При установке установщиком пусто: фактические суперадмины — `ADMIN_IDS` ∪ забравший бота одноразовой ссылкой; любой ID здесь делает claim инертным. |
| `BOT_LANGUAGE` | Нет (`ru`) | Язык UI бота: `ru` или `en`. |
| `SQLITE_SYNCHRONOUS` | Нет (`FULL`) | Режим надёжности SQLite; `FULL` — безопасный дефолт для control-plane. |
| `XRAY_PUBLIC_HOST`, `XRAY_REALITY_PUBLIC_KEY`, `XRAY_SNI`, `XRAY_SHORT_ID` | Для Xray-ключей | Параметры Reality, нужные клиентам. |
| `AWG_ENDPOINT_HOST`, `AWG_ENDPOINT_PORT`, `AWG_SERVER_PUBLIC_KEY` | Для AWG-ключей | Публичный AmneziaWG endpoint в клиентских конфигах. |
| `HYSTERIA2_HOST`, `HYSTERIA2_SNI` | Для Hysteria2-ключей | Публичный endpoint, нужный клиентам. Чистый QUIC на UDP/443 — `HYSTERIA2_OBFS_PASSWORD` задепрекейчен (salamander-обфускация убрана). |

📖 **Все переменные** (значения по умолчанию, диапазоны, security-заметки, legacy-aliases)
описаны в **[docs/configuration.ru.md](docs/configuration.ru.md)**. Шаблон для копирования с
комментариями — **[`.env.example`](.env.example)**.

## Развёртывание

Поставляемый systemd-юнит (`deploy/vpn-bot.service`) ожидает проект в `/opt/vpn-service`.
Поддерживаются две модели развёртывания:

- **Root-развёртывание (текущий дефолт — `XRAY_APPLY_MODE=api`, `User=root`).** Добавляет/удаляет ключи в работающем Xray, соединения других людей не рвутся ([исключения](docs/deployment.ru.md#открытые-соединения-при-изменении-ключа)). Sudo-хелперы не нужны.
- **Non-root развёртывание (privilege-helper mode, `User=vpn-bot`).** Усиленная модель: каждое привилегированное изменение бэкенда идёт через фиксированные sudo-хелперы. Здесь используйте `XRAY_APPLY_MODE=restart`/`reload`.

> ⚠️ **`XRAY_APPLY_MODE=api` требует root и несовместим с `PRIVILEGE_HELPERS_ENABLED=true`.**
> Бот откажет в запуске, если заданы оба. `deploy/vpn-bot.service` — авторитетный источник:
> каждый деплой перезаписывает системный юнит из него, поэтому модель меняют правкой файла в
> репозитории, а не установленного. Полное обоснование и разовая настройка Xray:
> **[docs/deployment.ru.md](docs/deployment.ru.md)**.

Пошаговая установка (обе модели), разовая настройка Xray API, smoke-чеклист после деплоя и
эксплуатация описаны в:

- **[docs/install.ru.md](docs/install.ru.md)** — установщик одной командой (`scripts/install.sh`) и claim первого суперадмина.
- **[docs/wizard.ru.md](docs/wizard.ru.md)** — мастер настройки в админ-панели (самопроверка, диагностический дамп, обновление) и второй фактор TOTP.
- **[docs/certificate.ru.md](docs/certificate.ru.md)** — TLS-сертификат (выпускает acme.sh, по реестру потребителей раскладывает бот), один токен Cloudflare бота и DNS-записи, которыми он владеет.
- **[docs/dns.ru.md](docs/dns.ru.md)** — «🌐 DNS-записи»: зоны токена и их записи из чата (A, AAAA, CNAME, TXT, MX), план → применение → проверка → откат, защита записей бота, что зависит от записи.
- **[docs/site.ru.md](docs/site.ru.md)** — сайт-приманка за REALITY self-steal и маскировкой Hysteria2: выкладка архива из бота, хранение и откат версий, события по расписанию, пул spiderX, который следует за его страницами.
- **[docs/ip-change.ru.md](docs/ip-change.ru.md)** — хостер перенёс основной сервер на другой IPv4: детектор смены адреса, «🌐 Смена IP» мастера (plan → apply → verify снаружи → rollback), прямые ссылки на DNS-имя.
- **[docs/deployment.ru.md](docs/deployment.ru.md)** — установка, обе модели, Xray API mode.
- **[docs/operations.ru.md](docs/operations.ru.md)** — runbook: health-проверки, backup/restore, восстановление из degraded, rollback.

### Деплой (`scripts/redeploy.sh` → `scripts/deploy.sh`)

Обратно совместимое изменение из `origin/main` выкатывают `scripts/redeploy.sh` — единой точкой
входа. Это тонкая обёртка: она делает fetch `origin/main`, перезапускает себя копией из
`origin/main`, если копия в checkout отличается (одна строка:
`redeploy: re-exec from origin/main (<sha>)`), извлекает `deploy.sh` прямо из вершины main
(никогда из рабочего дерева) и запускает его отдельно под systemd
(`systemd-run --unit=vpn-bot-deploy`), так что обрыв SSH никогда не оставит деплой сделанным
наполовину. Всю настоящую работу делает версионированный идемпотентный `deploy.sh`.

```bash
# 1. Сначала проверка (Phase 1 только на чтение, без изменений) — потом деплой.
sudo CHECK=1 bash scripts/redeploy.sh
sudo bash scripts/redeploy.sh

# FORCE=1 деплоит, даже когда HEAD уже равен origin/main:
sudo FORCE=1 bash scripts/redeploy.sh

# Обходы гейтов и настройки deploy.sh пишут в той же команде, после sudo:
sudo ALLOW_BACKEND_CONFIG_DRIFT=1 bash scripts/redeploy.sh
```

`CHECK=1` превращается в `PHASE1_ONLY=1` для `deploy.sh`; `FORCE=1` передаётся как есть.
`deploy.sh` работает под `systemd-run`, который не наследует окружение вызывающего, поэтому
обёртка передаёт явный allowlist (`DEPLOY_ENV_PASSTHROUGH` в `scripts/redeploy.sh` — источник
истины), каждое имя — только если оно задано и не пустое: каждый обход гейта `ALLOW_*`, который
читает `deploy.sh` (`ALLOW_MODEL_SWITCH`, `ALLOW_UNIT_DRIFT`, `ALLOW_BACKEND_CONFIG_DRIFT`,
`ALLOW_SCHEMA_DOWNGRADE`, `ALLOW_SSH_CHANGE`), `DRIFT_ACCEPTED` (какие расхождения они вправе оставить,
[docs/drift.ru.md](docs/drift.ru.md)), таймауты `SCHEMA_WAIT_TIMEOUT` и
`HY2_AUTH_BIND_TIMEOUT`, настройки тестов Phase 1 `FORCE_TESTS`, `PHASE1_STAMP_TTL`, `PHASE1_REUSE_STAMP`,
`PHASE1_TEST_MEMORY_MAX` и `PHASE1_TEST_SWAP_MAX`, `DEPLOY_REF` (ревизия, которую деплоит relay)
и `ROLLBACK_ARCHIVE` / `DEPLOY_ROLLBACK` (откат версии,
[docs/version-rollback.ru.md](docs/version-rollback.ru.md)). `ALLOW_*`, которого обёртка не
знает, — опечатка или новый флаг, забытый в списке, — останавливает её до любых действий, с
перечнем принимаемых имён. Строка `deploy.sh env:` в её выводе называет каждую переданную
переменную, так что уже прогон с `CHECK=1` показывает, дойдёт ли флаг и до настоящего деплоя.
Пишите переменные после `sudo`: в `ALLOW_X=1 sudo bash …` sudo сбрасывает окружение, и они
теряются.

Обёртка **не** трогает хелперы вне репозитория в `/usr/local/sbin` — `deploy.sh` обновляет их
сам в Phase 2 (см. ниже), так что обычный передеплой держит их в синхроне с checkout.

<details><summary>Что внутри / no-wrapper fallback (запуск без обёртки)</summary>

`redeploy.sh` выполняет эквивалент:

```bash
git -C /opt/vpn-service fetch origin main
# (здесь он перезапускает себя как scripts/redeploy.sh из origin/main, если копия в checkout отличается)
# Новый файл только для root с непредсказуемым именем — не фиксированный путь в /tmp, где
# другой локальный аккаунт мог создать его заранее и сохранить запись в то, что запустит root.
DEPLOY_SH="$(sudo mktemp -p /root deploy.XXXXXXXX.sh)"
git -C /opt/vpn-service show origin/main:scripts/deploy.sh | sudo tee "$DEPLOY_SH" >/dev/null
sudo systemctl reset-failed vpn-bot-deploy 2>/dev/null || true
sudo systemd-run --unit=vpn-bot-deploy --collect --pty \
  env bash -c "bash $DEPLOY_SH 2>&1 | tee /root/deploy-$(date -u +%Y%m%dT%H%M%SZ).log"
```

Для вариантов с проверкой и FORCE и для любой настройки `deploy.sh` пишите присваивания сразу
после `env` в строке `systemd-run` — `env PHASE1_ONLY=1`, `env FORCE=1`, `env ALLOW_X=1`:

```bash
sudo systemd-run --unit=vpn-bot-deploy --collect --pty \
  env ALLOW_BACKEND_CONFIG_DRIFT=1 bash -c "bash $DEPLOY_SH 2>&1 | tee /root/deploy-$(date -u +%Y%m%dT%H%M%SZ).log"
```

Это и последнее средство, когда обёртка не может передать флаг. Работает `redeploy.sh` из
`origin/main`: после fetch копия в checkout, которая от него отличается, перезапускается им, так
что передаются имена из списка `origin/main`. Checkout, сделанный до этого изменения, ещё
запускает свою копию; один раз запустите копию из `origin/main` руками
([docs/operations.ru.md](docs/operations.ru.md#какая-копия-redeploysh-работает)).
</details>

> **Обязательный первый шаг на новом хосте — `CHECK=1` (`PHASE1_ONLY=1`).** Перед *первым*
> настоящим деплоем на любом хосте один раз запустите обёртку в режиме проверки. Она выполняет
> всю Phase 1 только на чтение (guards, lock, fetch, предусловия, вердикт CI для коммита — а если
> его нет, ruff / compileall / pytest в изолированном worktree, — миграция копии живой базы, определение модели, pre-flight-матрица, гейт смены модели, проверки
> юнитов и sudoers, поиск расхождений юнитов и хелперов, классификация `UNIT_SET`, снимок
> исходного состояния), печатает полный отчёт и выходит с `0`, **не входя в Phase 2** — ни
> `systemctl stop`, ни изменений конфигов, юнитов, venv или хелперов. От `FORCE` она не зависит
> (запускается, даже когда checkout уже совпадает с `origin/main`).
>
> ```bash
> sudo CHECK=1 bash scripts/redeploy.sh
> ```
>
> Прочитайте отчёт, прежде чем разрешать настоящий деплой. В нём явно сказано: найденный `MODE`
> и факты, из которых он выведен (входящий `User`, установленный `User`, `.env`); результат
> pre-flight-матрицы; любое расхождение юнитов вместе с точными командами `install` /
> `systemctl`, чтобы применить его руками; любое **расхождение хелперов** вне репозитория в
> `/usr/local/sbin` (только для сведения — настоящий деплой сам обновляет эти хелперы, так что
> ни ручного шага, ни ключа обхода); класс каждого члена `UNIT_SET` (`normal` / `state-only` /
> `timer-backed` / `NOT INSTALLED (skipped)`) и его текущие `is-active`/`is-enabled`; **громкий**
> список имён из `deploy/managed-units.list`, **которых нет на хосте** (ошибка конфигурации:
> неверное или переименованное имя молча выводит юнит из-под страховки, так что исправьте
> `deploy/managed-units.list` под настоящие имена); и факты пути отката WARP (таблица маршрутов
> в десятичном виде из `awg show <iface> fwmark` и проверка `ip rule from $WARP_SRC`), чтобы путь
> отката был проверен **до того**, как откат понадобится.

Если checkout уже совпадает с `origin/main`, ничего не делается (`FORCE=1` это отменяет).
*До* того, как тронуть production, скрипт берёт вердикт CI для коммита, а если его нет, сам гоняет
ruff/compileall/pytest в изолированном worktree
([docs/deployment.ru.md](docs/deployment.ru.md#вердикт-ci-вместо-набора-тестов)); обновляет копию живой базы,
определяет модель привилегий (api-root или helper-nonroot) и отказывает при несовпадении юнита и
`.env` **без простоя**, делает бэкап БД и конфигов control plane, а при любой проваленной проверке
откатывает код, venv, БД, конфиги и юнит — бот остаётся работать. Он также переустанавливает
любой хелпер вне репозитория в `/usr/local/sbin` (например, `vpn-bot-warp-routes`), чья
установленная копия разошлась с checkout, и перезапускает `warp-routes.service`, когда этот
хелпер изменился, — так исправленный хелпер больше не может остаться работать в старом виде после
деплоя. По той же причине он перезапускает **sidecar-юниты, которые выполняют тот же код из своих
юнитов**, — эндпоинт подписки и эндпоинт авторизации Hysteria2 — если они были активны до деплоя,
так что изменение в `subscription_server/` или `hy2_auth/` больше не уходит только в бота
([runbook](docs/operations.ru.md#деплой-перезапускает-и-sidecar-юниты)); откат перезапускает те же
юниты снова на восстановленном коде. Прежде чем бот стартует на только что установленных
зависимостях, новый venv должен собрать TLS-контекст, который aiogram строит при первом запросе
(`ssl.create_default_context(cafile=certifi.where())`), иначе деплой откатывается; а живой
checkout всегда остаётся на локальной `main` (`git checkout -f -B main origin/main`), на какой бы
ветке он ни был найден ([runbook](docs/operations.ru.md#pre-deploy-чеклист)). Смена модели юнита
требует `ALLOW_MODEL_SWITCH=1` (после того как хост перенесён на новую модель); ожидающие
изменения других юнитов `deploy/*.service` всплывают как проверка расхождений
(`ALLOW_UNIT_DRIFT=1`, чтобы её обойти). Повседневная эксплуатация — в
[docs/operations.ru.md](docs/operations.ru.md).

> **Авторитет модели и границы.** `deploy/vpn-bot.service` из `origin/main` — источник истины,
> он определяет устанавливаемую модель привилегий. Скрипт выполняет только *обратно совместимый
> деплой в той же модели*: на хосте, чья установленная модель отличается от объявленной в юните
> (например, хост helper-nonroot против юнита root+api по умолчанию), каждый запуск
> срабатывает на гейте смены модели и отказывает без простоя. `main`, из которой вы деплоите,
> должна нести юнит той модели, которая у вас реально работает.
>
> **Окно данных при откате.** При проваленной проверке скрипт восстанавливает БД из снимка,
> снятого *до* старта нового кода. Всё, что новый бот успел записать, пока работал во время
> health-проверок после старта, откатывается вместе с ним. Окно короткое (секунды), но не нулевое.

## Политика жизненного цикла доступа

**Роли.** Доступ разделён на уровни:

- **Суперадмин** — каждый ID из `ADMIN_IDS` и тот, кто забрал бота ссылкой установщика. Полный контроль, включая назначение/снятие роли модератора и любые действия с бэкендами и пользователями.
- **Модератор** — назначается суперадмином из админ-панели (переменной окружения для этого нет). Входит в свою панель кнопкой «🛡 Панель модератора» в главном меню (или командой `/moderator`). Может одобрять/отклонять заявки на доступ, блокировать/разблокировать пользователей, ставить и снимать паузу и вести пользователей, но **не может** назначать/снимать роль модератора, блокировать другого модератора или суперадмина, а также управлять ключами/прокси чужих владельцев (это остаётся за суперадмином или самим владельцем).
- **Одобренный пользователь** — выдаёт и ведёт свои ключи/прокси-доступ.
- **Ожидающий** — ждёт одобрения; **Заблокированный** — доступ к боту отозван.

- Одобренные пользователи могут создавать свои ключи Xray/AWG/Hysteria2, просматривать свои активные конфигурации и статистику, редактировать заметки к своим ключам.
- Одобренные пользователи могут получать и просматривать свой SOCKS5/MTProto proxy access при включённом backend.
- Revoke/delete **VPN-ключей** (Xray/AWG/Hysteria2) доступны **владельцу ключа и администратору**: владелец видит кнопки отзыва/удаления в разделе своих ключей, а прямые callback/service-вызовы проверяют владение (чужой ключ отклоняется). Revoke/delete **proxy-доступа** (SOCKS5/MTProto) — **только для администраторов**.
- Блокировка пользователя — действие модератора/администратора: блокирует доступ к боту и пытается отозвать активные/проблемные VPN-ключи и proxy access (модератор не может заблокировать другого модератора или суперадмина).
- В `MTPROTO_MODE=static` блокировка/отзыв только деактивирует запись в боте/SQLite; скопированный общий секрет работает до ротации. В `MTPROTO_MODE=managed` admin revoke удаляет секрет этого пользователя из managed active list, не затрагивая других.

## Backend Degraded Mode

Бот помечает backend как DEGRADED, когда сверка не может подтвердить, что SQLite и серверный
runtime безопасно изменять автоматически. DEGRADED специфичен для каждого backend — например,
Xray DEGRADED блокирует только Xray create/revoke/delete; остальные бэкенды продолжают работать,
если они не DEGRADED. В панели администратора раздел `Диагностика серверов` показывает
`OK`/`DEGRADED` по каждому бэкенду с причиной без секретов. Xray, AWG и SOCKS5 бот сверяет заново в
фоне, пока всё не сойдётся, с одним сообщением о сбое и одним о восстановлении; подробности по каждому
бэкенду — в [docs/operations.ru.md](docs/operations.ru.md#восстановление-из-degraded).

## Разработка

Установите runtime и dev-зависимости и запустите те же проверки, что и CI:

```bash
python -m pip install --require-hashes -r constraints-hashed.txt
python -m pip install --require-hashes -r constraints-dev-hashed.txt

make check                 # все проверки ниже, кроме test-rss, одним запуском
make lint                  # ruff из закреплённого .venv-lint/ (не из PATH)
make compile               # python -m compileall .
make typecheck             # mypy --strict по MYPY_PATHS — единственному списку в Makefile
make typecheck-scripts     # mypy --strict по Python-хелперам без расширения
make shellcheck            # bash-скрипты (нужен shellcheck в PATH)
make test                  # pytest, покрытие >= 71% и пороги по слоям
make audit                 # pip-audit по requirements + constraints
make audit-dev             # pip-audit по набору для разработки и тестов
make test-rss              # весь pytest так, как его гоняет Phase 1 deploy.sh, под бюджетом пика RSS
```

GitHub Actions запускает эти проверки без production-секретов и живых сервисов. Workflow
контрибуции, процесс обновления зависимостей (`make update-hashes`) и конвенции кода — в
[CONTRIBUTING.md](CONTRIBUTING.md).

## База данных

SQLite — локальный backend хранилища; путь по умолчанию `/opt/vpn-service/data/vpn.db`.
`init_db.py` применяет инициализацию схемы/миграции, и бот также инициализирует базу при
старте. Текущие таблицы:

- пользователи и доступ: `users`, `user_limits`, `access_requests`, `claimed_superadmins`, `totp_credentials`,
  `totp_backup_codes`;
- ключи и прокси: `vpn_keys`, `key_types`, `key_bundles`, `bundle_templates`, `routing_profiles`, `trial_key_requests`, `proxy_entries`,
  `proxy_accesses`;
- трафик: `vpn_key_traffic_stats`, `deleted_key_traffic_archive`, `traffic_hourly`;
- relay и DNS: `relays`, `server_policies`, `server_hidden_templates`, `relay_pairings`, `relay_names`, `dns_records`, `failover_names`;
- WARP: `warp_settings`, `warp_split_sources`, `warp_split_prefixes`, `warp_split_exclusions`,
  `warp_split_baseline`, `warp_split_pending`, `warp_split_runs`;
- бот и сервер: `audit_log`, `announcement_batches`, `announcement_deliveries`, `user_texts`, `user_text_flags`,
  `protocol_modules`, `server_status_settings`, `maintenance_settings`, `wizard_runs`.

`schema_meta` внутренне отслеживает применённую версию схемы.

## Документация

| Документ | Содержимое |
|---|---|
| [docs/configuration.ru.md](docs/configuration.ru.md) | Полный справочник переменных окружения (все бэкенды, WARP, legacy-aliases). |
| [docs/deployment.ru.md](docs/deployment.ru.md) | Установка для обеих моделей, Xray API mode, разовая настройка сервера, smoke-чеклист. |
| [docs/operations.ru.md](docs/operations.ru.md) | Production runbook: health-проверки, backup/restore, восстановление из degraded, rollback, ручная проверка. |
| [docs/install.ru.md](docs/install.ru.md) | Установщик одной командой (`scripts/install.sh`) и ссылка claim первого суперадмина. |
| [docs/first-setup.ru.md](docs/first-setup.ru.md) | «🧭 Первичная настройка»: от свежей установки без протоколов до рабочего сервера, по шагам в Telegram. |
| [docs/protocol-install.ru.md](docs/protocol-install.ru.md) | Установка протокола из бота («📦 Установить» в модулях протоколов): режим мастера `protocol`, его план, verify и откат. |
| [docs/protocol-uninstall.ru.md](docs/protocol-uninstall.ru.md) | Выключить протокол в боте или удалить его с сервера. |
| [docs/subscription.ru.md](docs/subscription.ru.md) | Эндпоинт all-in-one подписки (`python -m subscription_server`, `GET /sub/{token}`): ключи бандла одной подпиской: ссылки в base64, конфиг Mihomo, sing-box или Xray, а браузеру — страница; ссылка поддержки и объявление, которые показывают приложения. |
| [docs/servers.ru.md](docs/servers.ru.md) | «🖥 Серверы»: что выдаётся через main и через каждый relay — в подписках, в каких шаблонах скрыт, кому одиночные ключи, какие протоколы; переключатели ничего не удаляют; закрытие сервера с отзывом ключей (план с именами тех, кто потеряет доступ, TOTP, фоновый прогон, который переживает рестарт), одно уведомление с заменой, открытие снова. |
| [docs/access-limits.ru.md](docs/access-limits.ru.md) | Пауза человека, подписки или ключа, лимит трафика и срок: кнопки админа, что останавливает доступ и возвращает тот же самый, что видит человек, что делает каждый backend, когда отзывается истёкший ключ. |
| [docs/devices.ru.md](docs/devices.ru.md) | Лимит устройств по HWID: что занимает место, общий лимит и свой у человека, что получает приложение вместо серверов, кого лимит оставит без подписки, «📱 Устройства» у админа и у человека, что хранится. |
| [docs/key-templates.ru.md](docs/key-templates.ru.md) | Шаблоны подписок и ключей («🧩 Шаблоны»): «Базовая» / «Расширенная» и свои шаблоны админа, все редактируемые (участники × маршруты, порядок, шаблоны имён с плейсхолдерами, {rand} хранится у ключа, описание на экране выбора на двух языках), заводской вид, удаление с переносом, типы одиночных ключей и кто может их выдать, кому виден шаблон, «применить к существующим» и перенос (план, затем каждая подписка атомарно, TOTP `key_templates_apply`). |
| [docs/user-texts.ru.md](docs/user-texts.ru.md) | Тексты для пользователей: правила, приветствие, контакт техподдержки, уведомления и целые ответы «Частых вопросов» — собственные тексты владельца на двух языках, меняются в «📢 Рассылки → ✏️ Тексты бота», обновление их сохраняет; что видно, когда своего нет, разметка и подстановки, как это хранится. |
| [docs/key-types.ru.md](docs/key-types.ru.md) | Свои типы ключей: заводской тип с собственными настройками клиента в ссылке (fingerprint, spiderX, режим XHTTP, padding, POST, `xmux`), допустимые значения и границы сервера, когда изменение доходит до людей, `{type}`, `own:<код>`, удаление. |
| [docs/routing.ru.md](docs/routing.ru.md) | «🧭 Маршрутизация»: правила, которые подписка отдаёт приложениям Happ, INCY и v2rayTun, — какие сайты идут напрямую, через VPN или никуда; профили кнопками, текстом или из ссылки `happ://routing/…`; профиль по умолчанию, свой у шаблона, переключатель у человека; после деплоя выключено, как «выключить» доходит до приложений. |
| [docs/geo-files.ru.md](docs/geo-files.ru.md) | «📦 Geo-файлы»: урезанные `geoip.dat` и `geosite.dat` для этих правил с этого сервера вместо 28 МБ с GitHub — только нужные категории, свои категории, расписание, прошлая версия, проверка раздачи, куда пойдёт сайт; после деплоя выключено. |
| [docs/miniapp.ru.md](docs/miniapp.ru.md) | «🧩 Мини-апп»: редактор шаблонов и своих типов ключей как страница внутри Telegram на GitHub Pages — что владелец включает один раз, что страница получает и возвращает, ограничения Telegram, свой домен мастером, возврат. |
| [docs/zero-cli.ru.md](docs/zero-cli.ru.md) | Без консоли: что делается из бота, что — ботом-спасателем, а что остаётся за консолью и почему |
| [docs/wizard.ru.md](docs/wizard.ru.md) | Мастер настройки (фиксированные root-helper'ы в своём systemd-юните: план → apply → verify → rollback; самопроверка, диагностический дамп, обновление) и второй фактор TOTP суперадминов, его аварийный сброс. |
| [docs/parameters.ru.md](docs/parameters.ru.md) | «⚙️ Параметры»: пороги, интервалы, сроки и лимиты из `.env` меняются в боте — черновик, один экран «было → стало» и один запуск, который проверяет файл настоящим `load_settings`, перезапускает тех, кто его читает, и возвращает прежний, если бот не поднялся. |
| [docs/drift.ru.md](docs/drift.ru.md) | «⚠️ Что разошлось»: обновление остановилось, потому что сервер разошёлся с репозиторием — каждая остановка с кодом, обеими сторонами и выбором: «🔧 Привести к репозиторию» (бэкап, проверка, автооткат) или «➡️ Оставить как есть и обновить» на один запуск. |
| [docs/repair.ru.md](docs/repair.ru.md) | «🔧 Починить» — кнопки под отчётом самопроверки: упавшая служба, права, программы бота, файрвол, WARP, место на диске; что не запускается никогда |
| [docs/fleet-update.ru.md](docs/fleet-update.ru.md) | «⬆️ Обновить все серверы» — relay один за другим, основной сервер последним, одно подтверждение и одно сообщение, которое переживает перезапуск бота; уведомление о новом релизе |
| [docs/rescue-bot.ru.md](docs/rescue-bot.ru.md) | «🛟 Бот-спасатель» — второй бот: пишет, когда основной не работает, показывает причину и лог, перезапускает его и откатывает версию |
| [docs/dns.ru.md](docs/dns.ru.md) | «🌐 DNS-записи»: зоны → записи → запись, план → «✅ Применить» (TOTP `dns_record`) → проверка → откат, записи бота (🤖, шаг «это сломает …»), что зависит от записи (🔗), backoff на 429, один сервисный API над Cloudflare. |
| [docs/certificate.ru.md](docs/certificate.ru.md) | TLS-сертификат: `vpn-bot-cert` (реестр потребителей, атомарная раскладка с откатом по группам, выпуск / продление / принятие), «🔐 Сертификат и DNS», один токен Cloudflare бота и его DNS-записи (всегда `proxied=false`). |
| [docs/site.ru.md](docs/site.ru.md) | Сайт-приманка: `vpn-bot-site` (архив распаковывается и проверяется в изоляции, одна атомарная подмена каталога, последние пять версий хранятся, verify каждой страницы по h2 с откатом), «🌐 Сайт», `XRAY_SPIDER_X_POOL` следует за страницами сайта. |
| [docs/backup-restore.ru.md](docs/backup-restore.ru.md) | Полный бэкап, восстановление и переезд бота на новый сервер одним запуском `install.sh`. |
| [docs/version-rollback.ru.md](docs/version-rollback.ru.md) | Откат главного сервера к версии бэкапа деплоя и relay — к предыдущему релизу. |
| [docs/core-update.ru.md](docs/core-update.ru.md) | Обновление Xray / Hysteria2 до любого релиза (pre-release, понижение) или откат к бинарнику, сохранённому на сервере, без скачивания; минимальные версии для живого конфига; geodata Xray; сначала живой конфиг проверяется новым бинарником, затем атомарная подмена, verify (запущенный бинарник, API, журнал), откат; необязательное уведомление о новых версиях. |
| [docs/packages.ru.md](docs/packages.ru.md) | Обновление пакетов ОС из бота на главном сервере и relay: ежедневная проверка (метка риска и последствие у каждого пакета, неработающий источник apt — отдельной строкой), наборы по меткам и что с чем связано, порядок серверов, вопрос для нейросети, режимы (вручную / security автоматически в окне), уведомления по уровням и unattended-upgrades, предпроверки (dpkg lock, dpkg --audit, диск, связь relay), неинтерактивный запуск с сохранением изменённых conffile, needrestart, отчёт, нужная перезагрузка и проверка DKMS-модуля amneziawg для нового ядра. |
| [docs/timezone.ru.md](docs/timezone.ru.md) | Часовой пояс, в котором бот показывает и читает все времена (по умолчанию UTC+3, можно другой сдвиг или пояс IANA; хранится всё в UTC, смена ничего не сдвигает), и экран расписания: окно обновлений, плановые перезагрузки main и relay, бэкап, ежедневные проверки, и почему окно, пересекающееся с перезагрузкой, не принимается. |
| [docs/reality-rotation.ru.md](docs/reality-rotation.ru.md) | Новый ключ X25519 и/или shortId REALITY — с планом, который до изменений говорит, что сломается. |
| [docs/compromise.ru.md](docs/compromise.ru.md) | После утечки: один прогон меняет всё, что могло утечь, одна рассылка сообщает каждому затронутому, что импортировать заново. |
| [docs/reboot.ru.md](docs/reboot.ru.md) | Безопасный ребут главного сервера и отчёт бота после каждой загрузки. |
| [docs/domain-change.ru.md](docs/domain-change.ru.md) | Перенос сервера на другой домен: режим мастера `domain`, его план, verify и откат. |
| [docs/ip-change.ru.md](docs/ip-change.ru.md) | Смена IP основного сервера: что зависит от адреса, детектор (`IP_DRIFT_CHECK_INTERVAL`), режим `ipchange` (`.env`, anti-loop маршрут WARP, A-записи бота и failover-набор, проверка снаружи через агента relay, откат), «🔗 Ссылки на DNS-имя» и «обновите ключ», статический netplan. |
| [docs/host-state.ru.md](docs/host-state.ru.md) | Файлы хоста вне чекаута: что deploy.sh ставит, чинит и удаляет, о чём только сообщает, `ALLOW_SSH_CHANGE`; действуют ли они (инварианты хоста: BEATEN / MISMATCH / LATENT — при деплое, при загрузке и раз в сутки). |
| [docs/hysteria.ru.md](docs/hysteria.ru.md) | Hysteria2 (apernet v2): data plane, эндпоинт `hy2_auth`, Traffic Stats API, health и восстановление. |
| [docs/proxy.ru.md](docs/proxy.ru.md) | SOCKS5/Dante и MTProto (static + managed): развёртывание и восстановление. |
| [docs/warp.ru.md](docs/warp.ru.md) | WARP-сокрытие исходящего IP: формат конфига, установка, proxy egress, selective-split. |
| [docs/xray-xhttp-inbound.ru.md](docs/xray-xhttp-inbound.ru.md) | Разовая серверная настройка транспорта VLESS XHTTP / XHTTP. |
| [docs/relay.ru.md](docs/relay.ru.md) | L4-relay (ключи «через relay»): топология, DNS, одна модель relay (с агентом и без), установка relay самим ботом по паролю root или по своему ключу, команда для консоли, экран relay в админ-панели, монитор, ограничения. |
| [docs/failover.ru.md](docs/failover.ru.md) | «🛡 Отказоустойчивость»: экран и учебная проверка, внутренние (в РФ) и внешние relay, кто на кого форвардит, внутренний relay сам выбирает апстрим, бот переводит DNS-имена на запасной сервер и обратно, прокси и резервный URL подписки через relay, проверки с точки зрения РФ. |
| [docs/releasing.ru.md](docs/releasing.ru.md) | Выпуск релиза: релизный PR (версия, changelog, текст релиза), что после мержа делает workflow `Release` и что делать, если он упал. |
| [docs/backend-config-sync.ru.md](docs/backend-config-sync.ru.md) | Конфиги Xray/AmneziaWG с совладением: границы владения, трекнутые скелеты, гейт расхождений, установщик-слияние, bootstrap. |
| [docs/security/privilege-separation-plan.ru.md](docs/security/privilege-separation-plan.ru.md) | Архитектура non-root privilege separation и контракты хелперов. |

Английские оригиналы — рядом, без суффикса `.ru`.

## Статус проекта

Ранний self-hosted проект. Пригоден как специализированный бот управления VPN, но
production-использование требует тщательной проверки, серверного тестирования, операционных
резервных копий, дисциплины работы с секретами и hardening окружающей инфраструктуры
Xray/AWG/сервера.

## Лицензия

MIT License. См. [LICENSE](LICENSE).

Сторонние runtime-зависимости сохраняют свои лицензии (все permissive —
MIT / MIT-CMU / MIT-0 / Apache-2.0 / BSD / MPL-2.0 / PSF — совместимы с распространением под MIT).
