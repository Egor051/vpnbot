# Production Operations Runbook

Операционные процедуры для работы бота в production: предварительные проверки, health-проверки,
backup/restore, восстановление по бэкендам из degraded, rollback и ручная проверка.

## Pre-deploy чеклист

- `.env` существует, не закоммичен и доступен только оператору/root.
- Родительский каталог `DB_PATH` и `LOG_DIR` существуют и не доступны для чтения всем.
- Установленный systemd unit соответствует `deploy/vpn-bot.service`. В дефолте root+api: `User=root`, `Group=root`, `ProtectSystem=false`, `RuntimeDirectory=vpn-bot`, `BOT_LOCK_PATH=/run/vpn-bot/vpn-bot.lock`.
- Для root+api: `PRIVILEGE_HELPERS_ENABLED=false` (или отсутствует), `XRAY_APPLY_MODE=api`, `XRAY_INBOUND_TAG` задан, `XRAY_STATS_SERVER` указывает на адрес Xray API. Для non-root helper mode: `PRIVILEGE_HELPERS_ENABLED=true`, пути хелперов на `/usr/local/sbin/vpn-bot-*`, `/etc/sudoers.d/vpn-bot` проходит `visudo -cf`.
- `python deploy/check-nonroot-helper-mode.py` проходит перед перезапуском сервиса (non-root).
- Конфиг Xray существует по `XRAY_CONFIG_PATH` и валиден до того, как бот начнёт в него писать.
- Конфиг/интерфейс AWG существуют, если будут выдаваться AWG-ключи.
- Правила firewall известны перед открытием VPN-портов.
- Место назначения backup существует и файлы не доступны для чтения всем.
- Код, файлы деплоя и `.venv` недоступны для записи от `vpn-bot` или других недоверенных пользователей.
- Если включён managed MTProto, `vpn-bot.service` не имеет `ReadWritePaths=/etc/systemd/system`; MTProxy wrapper/drop-in установлены вручную и не содержат сырых секретов.
- Если включён managed MTProto, `/etc/mtproxy/vpn-bot/managed-secrets.json`, `mtproxy.env` и `backups/*` доступны для чтения только root/операторам.

**Точка входа деплоя.** `origin/main` выкатывается одной обёрткой — сначала проверка, потом деплой:

```bash
sudo CHECK=1 bash scripts/redeploy.sh    # read-only Phase 1 (PHASE1_ONLY=1) — прочитайте отчёт
sudo bash scripts/redeploy.sh            # деплой
```

`redeploy.sh` делает fetch `origin/main`, переисполняет себя копией из `origin/main`, если копия в
чекауте отличается ([ниже](#какая-копия-redeploysh-работает)), и запускает `deploy.sh` из вершины
`origin/main` в отдельном transient-юните systemd.

**Живой чекаут всегда стоит на локальной ветке `main`.** Phase 2 продвигает дерево командой
`git checkout -f -B main <sha>`, где `<sha>` — коммит, на который указывал `origin/main` сразу после
fetch в Phase 1, то есть тот, что Phase 1 протестировала, даже если `origin/main` с тех пор сдвинулся
(fetch делают и «plan» визарда, и запуск с `CHECK=1`); rollback возвращает его через
`git checkout -f -B main <PREV_SHA>`. Раньше выполнялся `git reset --hard origin/main`, который
двигает *ту* ветку, что сейчас checked out: на хосте, оставленном на feature-ветке, каждый деплой
переписывал эту ветку на вершину `main`, а `git status` показывал ветку, которой на хосте на
самом деле не было. Если чекаут уже на `origin/main`, no-op запуск (без `FORCE`) всё равно
переводит его на `main` — коммит тот же, файлы не меняются, ничего не перезапускается. Phase 1
печатает `WARN` (а отчёт `PHASE1_ONLY` — строку `branch :`), если чекаут на другой ветке или на
detached HEAD; настоящий деплой останавливается до любых мутаций, если `main` checked out в
другом worktree. Ветка, на которой стоял чекаут, остаётся как есть.

**Слитые локальные ветки убираются после успешного деплоя (обе роли).** Когда деплой уже
состоялся (DEPLOY OK больше не может откатиться), каждая локальная ветка из
`git for-each-ref --merged origin/main refs/heads/` — кроме той, на которой стоит чекаут, и
`main` — удаляется, если её коммит — **предок `origin/main`**: это проверяется ещё раз прямо перед
удалением (`git merge-base --is-ancestor <sha> origin/main`), затем
`git update-ref -d refs/heads/<имя> <sha>` — git откажет, если ветка сдвинулась после листинга, —
и `git config --remove-section branch.<имя>`. Ветку с коммитом, которого нет в `origin/main`,
деплой не трогает никогда (**никогда не `-D`**). Остаются и ветки «в работе» — checked out в
другом worktree или под rebase/bisect в любом worktree, — и символическая ссылка-ветка
(update-ref удалил бы её цель).
Не `git branch -d`: он сверяет ветку с её upstream, а деплой фетчит только `main`, так что
`origin/<имя>` — устаревший remote-tracking ref, и локальная ветка «впереди» него; 2026-11-16 это
оставило 10 из 13 слитых веток на main-сервере. И не `git branch --merged`: на detached HEAD (relay
всегда такой) он печатает ещё и `(HEAD detached at <sha>)`. Любой отказ — только `WARN`.
Каждое удаление пишется в лог как `merged branch: Deleted branch <имя> (was <sha>)`; в DEPLOY OK
— строка `merged branches : N deleted …, M kept …`. Вернуть ветку:

```bash
git -C /opt/vpn-service branch <имя> <sha>
```

**Новый venv должен собрать TLS-контекст до того, как на нём стартует бот.** Сразу после
`pip install` + `pip check` Phase 2 выполняет в prod venv
`ssl.create_default_context(cafile=certifi.where())` — ровно то, что делает `AiohttpSession`
aiogram при первом запросе. После PR #269 новый бот падал на старте с `FileNotFoundError` на
`certifi/cacert.pem`, уходил в цикл перезапусков, и деплой откатывался; `pip check` такую поломку
не видит. Зависимости ставятся в живой venv уже после остановки `vpn-bot`, поэтому провал уходит
в обычный rollback (`.venv` ← `.venv.prev`, дерево → `PREV_SHA`), и бот на таком venv не
стартует вообще. Отчёт `PHASE1_ONLY` показывает ту же пробу на текущем venv (информационно),
`DEPLOY OK` — её результат на новом (`ssl/certifi : OK — <cafile>`).

**Обход гейтов и тюнинг-таймауты.** `deploy.sh` запускается через `systemd-run`, а тот стартует
его с чистым окружением. Поэтому переменные для `deploy.sh` пишутся в командной строке обёртки
и обязательно после `sudo`: сброс окружения в `sudo` иначе их потеряет.

```bash
sudo ALLOW_BACKEND_CONFIG_DRIFT=1 bash scripts/redeploy.sh
sudo CHECK=1 SCHEMA_WAIT_TIMEOUT=180 bash scripts/redeploy.sh
```

Обёртка пробрасывает явный allowlist (`DEPLOY_ENV_PASSTHROUGH` в `scripts/redeploy.sh`): все
`ALLOW_*`, которые читает `deploy.sh`, плюс `SCHEMA_WAIT_TIMEOUT`, `HY2_AUTH_BIND_TIMEOUT` и
`DEPLOY_REF` (ревизия, которую деплоит relay), каждую — только если она задана и не пуста. Окружение целиком не пробрасывается никогда. Строка
`deploy.sh env:` в выводе перечисляет всё проброшенное (`deploy.sh env: PHASE1_ONLY=1
ALLOW_BACKEND_CONFIG_DRIFT=1`), так что уже по отчёту `CHECK=1` видно, что флаг дойдёт и до
Phase 2. `ALLOW_*` вне allowlist (опечатка или новый флаг `deploy.sh`, который забыли добавить)
останавливает обёртку до fetch и запуска, со списком допустимых имён.

`PHASE1_ONLY` и `ROLLBACK_LIST` — собственные read-only режимы `deploy.sh`, а не ручки обёртки:
заданные в её командной строке (любым значением, кроме `0`), они так же рано приводят к отказу с
подсказкой, чем воспользоваться: `CHECK=1` для read-only Phase 1, `sudo ROLLBACK_LIST=1 bash
scripts/deploy.sh` для списка бэкапов. Раньше они молча отбрасывались, и `PHASE1_ONLY=1 bash
scripts/redeploy.sh`, задуманный как просмотр, запускал полный деплой прода.

Ещё обёртка отказывается работать, пока `vpn-bot-deploy` активен (или запускается/останавливается):
второй запуск раньше перезаписывал `deploy.sh`, который ещё читал идущий деплой. `deploy.sh`
пишется в `/run/vpn-bot-redeploy/deploy.sh` (каталог только для root; раньше — предсказуемый
`/tmp/deploy.sh`) новым файлом, который переименовывается поверх старого, а не переписывается на
месте.

### Какая копия `redeploy.sh` работает

`deploy.sh` всегда брался из `origin/main`, а `redeploy.sh` работал тот, что лежит в чекауте. На
хосте, чьё дерево отстаёт от `origin/main` (relay на теге релиза, любой хост, который давно не
деплоили), эта копия старше, и имя, добавленное с тех пор в `DEPLOY_ENV_PASSTHROUGH`, молча
терялось. Отклоняется только неизвестная `ALLOW_*`, остальные имена вообще не проверяются.
Замерено на relay 2026-11-16: чекаут на `1a87f67`, `sudo DEPLOY_REF=main bash scripts/redeploy.sh`
напечатал `deploy.sh env: <none>`, а `CHECK=1` в том же запуске дошёл (`PHASE1_ONLY=1`).

Теперь сразу после fetch обёртка побайтово сравнивает свой файл с
`git show origin/main:scripts/redeploy.sh`. Если они различаются, она пишет копию из
`origin/main` во временный файл (`mktemp`, права 0700) и делает ему `exec` с теми же аргументами
и окружением. В выводе — одна строка, а дальше весь запуск этой копии, включая её собственный
fetch:

```text
redeploy: fetching origin/main
redeploy: re-exec from origin/main (<sha>)
redeploy: fetching origin/main
redeploy: host HEAD=1a87f67  origin/main=<sha>
…
redeploy:   deploy.sh env: DEPLOY_REF=main
```

Второй запуск идёт с `REDEPLOY_REEXEC=1` и повторно себя не переисполняет, даже если между двумя
fetch прилетел push. Свой временный файл он удаляет при старте. Если копии совпадают (основной
сервер сразу после деплоя), ничего не печатается и ничего не меняется. Если копию из `origin/main`
использовать нельзя (такого пути там нет, `git show` упал, файл пуст или не парсится), обёртка
печатает две строки `redeploy: WARN:` и продолжает копией из чекаута, как раньше. В этом случае
проверьте строку `deploy.sh env:`.

Копия из чекаута по-прежнему работает в двух случаях, и в обоих копию из `origin/main` запускают
руками:

- **Чекаут с коммита до этого изменения** не умеет переисполняться вовсе. Это тот самый relay
  выше. Как только один деплой принесёт это изменение в чекаут, обёртка справится сама.
- **Отказ на неизвестную `ALLOW_*`** выполняется до проверки на root и до fetch, поэтому решает
  его копия из чекаута. `ALLOW_*`, появившаяся в `origin/main` позже коммита чекаута, будет
  отклонена как неизвестная.

```bash
sudo git -C /opt/vpn-service fetch origin main
```

```bash
sudo git -C /opt/vpn-service show origin/main:scripts/redeploy.sh | sudo tee /root/redeploy-main.sh > /dev/null
```

```bash
sudo CHECK=1 DEPLOY_REF=main bash /root/redeploy-main.sh
```

Переменные пишутся в последней строке так же, как для `scripts/redeploy.sh`. Эта копия совпадает
с `origin/main`, поэтому работает как есть; в `APP_DIR` она переходит сама.

Последнее средство, если флаг не может пробросить ни одна копия обёртки: запустить `deploy.sh`
руками, указав флаг в строке `systemd-run … env ALLOW_X=1 bash -c "bash $DEPLOY_SH …"`
(README, блок «no-wrapper fallback»).

## Деплой перезапускает и sidecar-юниты

`vpn-bot.service` — не единственный процесс, работающий на выкаченном чекауте. Тот же код
поднимают ещё два юнита, каждый со своим долгоживущим процессом, держащим код в памяти:

| Юнит (откуда берётся имя) | Пакет |
|---|---|
| `vpn-bot-subscription.service` (`SUBSCRIPTION_UNIT`) | `subscription_server/` — `GET /sub/{token}` |
| `vpnbot-hy2-auth.service` (`HYSTERIA2_AUTH_SERVICE_NAME` в `.env`) | `hy2_auth/` — HTTP-авторизация Hysteria2 |

Раньше Phase 2 перезапускала только бота, поэтому любой PR, трогающий `subscription_server/`,
`hy2_auth/`, `services/key_bundles.py` или общие форматтеры ссылок, уезжал **наполовину**: бот
отдавал новый код, sidecar продолжал отдавать старый из памяти, а отчёт деплоя был полностью
зелёным. Это не гипотеза: PR #281 выкатился 2026-08-08 в 13:56, а subscription-эндпоинт отдавал
прежний порядок ссылок без marks до случайной перезагрузки хоста в 15:20.

**Ручного шага рестарта после деплоя больше нет.** Phase 2 перезапускает эти юниты сама — после
того как `vpn-bot` подтверждён активным и пройден гейт владельца shared-WAL БД: sidecar открывают
тот же `vpn.db`, и рестарт поверх БД с неправильным владельцем — это ровно тот рестарт, который
превращает скрытую проблему прав в `unable to open database file`.

Правила намеренно узкие:

- **Решает pre-состояние.** Состояние каждого юнита снимается в Phase 1, до любых мутаций.
  Перезапускается только тот, что был **active** на момент, когда деплой застал хост.
- **Юнита нет → skip, и это не ошибка.** Оба юнита ставятся руками (drift), и деплой
  по-прежнему **не** устанавливает, не enable-ит и не запускает ни один из них. Хост без них —
  нормальный хост: протоколы модульные.
- **Был неактивен → остаётся неактивен.** Деплой не поднимает то, что оператор остановил.
- **Фатален ровно один случай:** был active до деплоя и не вернулся в `active` после нашего
  рестарта. Это регрессия, вызванная именно этим деплоем, и она уходит в обычный rollback.
  Всё остальное — информационно, включая порт, который не отвечает при активном юните.
- **Порту сначала дают время на bind.** Оба юнита — `Type=simple`: `active` сразу после старта
  процесса, а сокет появляется позже. Поэтому проверка порта после рестарта сначала повторяет
  попытки — каждые 2 с до `SUBSCRIPTION_BIND_WAIT` (по умолчанию 30 с; эндпоинту нужно ~20 с) и
  каждую секунду до `HY2_AUTH_BIND_TIMEOUT` (по умолчанию 20 с; hy2-auth нужно ~2 с) — и пишет
  фактическое время, например `listening on 127.0.0.1:8444 (bound after 2s)`. Порт, закрытый и
  после этого окна, — строка WARN с указанием окна (`NOT listening on 127.0.0.1:8444 within
  20s`), но никогда не rollback.
- **По строке на юнит в отчёте** — `restarted` / `skipped (was inactive)` / `skipped (absent)` —
  и в отчёте `PHASE1_ONLY`, и в финальном блоке `DEPLOY OK`, чтобы половинчатая выкатка была
  видна, а не молчала.
- **Rollback перезапускает их обратно.** Rollback после этого шага (находка в логах, упавший
  PR-хук, второй sidecar не поднялся после первого) перезапускает ровно те юниты, которые
  перезапустил деплой (никогда — отсутствующий или неактивный), когда дерево, venv и БД уже
  восстановлены и `vpn-bot` запущен, с теми же проверками и окнами на bind. Юнит, который не
  поднялся, — строка `!!! SIDECAR NOT RESTORED … MANUAL ACTION REQUIRED` в `ROLLBACK REPORT`;
  повторного rollback и повторных попыток нет.

> ⏱️ **Рестарт `vpnbot-hy2-auth` на секунды отбрасывает новые Hysteria2-хендшейки.** Эндпоинт
> намеренно **fail-closed** (`hysteria-server` получает `ok: false`, а не 5xx, когда ответ
> получить нельзя), поэтому каждый хендшейк, пришедший во время рестарта, отклоняется, и клиент
> повторяет попытку. Уже установленные сессии не затрагиваются — только новые подключения в этом
> окне. Ещё одна причина делать мутирующие деплои в спокойное окно; главная — [окно потери данных
> при откате](#rollback-после-неудачного-деплоя).

## Общая проверка работоспособности

```bash
cd /opt/vpn-service
python deploy/check-nonroot-helper-mode.py
sudo systemctl status vpn-bot --no-pager
sudo systemctl status vpnbot-hy2-auth hysteria-server --no-pager  # если включён Hysteria2
sudo journalctl -u vpn-bot -n 100 --no-pager
sqlite3 /opt/vpn-service/data/vpn.db "PRAGMA quick_check;"
.venv/bin/python -m compileall .
.venv/bin/python -m pytest
```

## Healthcheck-инструмент — preflight, postflight и диагностика администратора

> ⚠️ **Примечание:** `deploy/check-nonroot-helper-mode.py` предназначен для **non-root
> privilege-helper deployment model** (`User=vpn-bot` + `PRIVILEGE_HELPERS_ENABLED=true`). В
> **root+api mode** (`User=root` + `XRAY_APPLY_MODE=api`) чекер сообщит `FAIL: User=root` — это
> ожидаемо и корректно для root. Пропустите чекер в root mode; используйте
> `systemctl status vpn-bot` и панель диагностики администратора.

`deploy/check-nonroot-helper-mode.py` — обязательный preflight и postflight инструмент для
non-root privilege-separated развёртывания. Запускайте до и после каждого деплоя.

**Стандартный вывод (по умолчанию):**

```bash
cd /opt/vpn-service
python deploy/check-nonroot-helper-mode.py
```

Коды выхода:
- `0` — все проверки прошли (warnings информационные, не failures)
- `1` — одна или более проверок не прошла; устраните до запуска/перезапуска сервиса

**Machine-readable JSON (для автоматизации/CI):**

```bash
python deploy/check-nonroot-helper-mode.py --json
```

Формат JSON: `{"overall": "ok|warning|failed", "failures": N, "warnings": N, "checks": [{"status": "ok|warning|failed", "message": "..."}]}`

**Pre-start mode (по умолчанию — до `systemctl start vpn-bot`):**

```bash
python deploy/check-nonroot-helper-mode.py --mode pre-start
```

В `pre-start` отсутствие `/run/vpn-bot` ожидаемо (systemd создаёт `RuntimeDirectory` при старте)
и даёт warning, не failure.

**Post-start mode (после `systemctl start vpn-bot`):**

```bash
python deploy/check-nonroot-helper-mode.py --mode post-start
```

В `post-start` `/run/vpn-bot` должен существовать и быть writable для `vpn-bot`. Отсутствие —
failure.

**Что проверяет чекер:**

- `vpn-bot.service` содержит `User=vpn-bot`, `Group=vpn-bot`, `RuntimeDirectory=vpn-bot`, `RuntimeDirectoryMode=0700`, `ProtectSystem=strict`
- `vpn-bot.service` не содержит `User=root`, `Group=root`, `NoNewPrivileges=true`
- `/etc/sudoers.d/vpn-bot` root:root 0440, права на 4 фиксированных базовых хелпера (и, когда включён модуль WARP, на его хелперы `vpn-bot-warp-*` / `vpn-bot-warp-split-*`), без широких грантов (`NOPASSWD: ALL`, `ALL=(ALL) ALL` или любой `= [(runas)] [TAG:] ALL` при любой расстановке пробелов: `NOPASSWD:ALL` тоже считается)
- Бинарники хелперов root:root 0755
- `/opt/vpn-service`, `.venv`, `deploy` не доступны для записи от `vpn-bot`
- Существование и writability `/run/vpn-bot` (зависит от mode)
- `.env` не world-readable и доступен для чтения от `vpn-bot`
- SQLite `PRAGMA quick_check`
- Синтаксическая проверка конфига Xray (`xray run -test -config`)
- Strip-проверка конфига AWG (`awg-quick strip`)
- MTProxy managed files читаемы и структурно корректны (JSON)
- `sudo -n <helper> status` выполняются успешно (sudoers grants работают end-to-end). Под root (так её запускает деплой) проверка спрашивает `sudo -n -l -U vpn-bot <helper> status`: root может запустить любой хелпер, поэтому о чём-то говорит только грант пользователя бота
- `systemctl is-active` для: `vpn-bot`, `xray`, `awg-quick@awg0`, `danted`, `mtproxy`

**Диагностика администратора в боте (по запросу):**

Откройте панель администратора в Telegram → *Диагностика backend*. Выполняется live read-only
healthcheck и отображается:

```
Diagnostics  OK
2026-05-12 10:30:00 UTC

✓ Non-root OK (uid=1001)
✓ PRIVILEGE_HELPERS_ENABLED=true
✓ Xray: OK
✓ AWG: OK
✓ Hysteria2: OK        (при HYSTERIA2_ENABLED; liveness data plane, выдачу ключей не гейтит)
✓ SOCKS5: OK
✓ MTProto: OK
✓ SQLite PRAGMA quick_check: ok
✓ vpn-bot: active
✓ xray: active
✓ awg-quick@awg0: active
✓ vpnbot-hy2-auth: active   (когда включён Hysteria2)
...
```

Общий статус: `OK / WARNING / DEGRADED / FAILED`. Секреты, токены, приватные ключи и сырые
hex-значения не показываются — только безопасный статус и причина.

**Признаки, требующие rollback:**

- `FAIL: ... User=root` — сервис настроен на запуск под root (ожидаемо в root+api; failure только в non-root helper mode)
- `FAIL: ... NOPASSWD: ALL` — присутствует широкий sudo grant
- `FAIL: ... writable by vpn-bot` на каталогах кода/venv/deploy
- SQLite `PRAGMA quick_check` возвращает что-то кроме `ok`
- Бот запускается, выдаёт ключ, но Xray/AWG немедленно DEGRADED с ошибкой config apply
- `sudo -n <helper> status` возвращает permission errors — sudoers некорректен
- Бинарник хелпера не root:root 0755

При необходимости см. [Rollback после неудачного деплоя](#rollback-после-неудачного-деплоя).

## Аудит sudoers в deploy-гейте: артефакты cloud-init `NOPASSWD: ALL`

`scripts/deploy.sh` в Phase 1 (`check_sudoers_dir`) проверяет **весь** каталог
`/etc/sudoers.d/`, а не только `/etc/sudoers.d/vpn-bot`, до любых изменений:

- грант на обобщённый shell/интерпретатор в любом *активном* файле — hard-fail;
- грант `NOPASSWD: ALL` — hard-fail, если он достаёт до сервисного пользователя проекта —
  `vpn-bot`, `hysteria`, `mtproxy` или `User=` юнита бота — по имени, через их группу
  (`%vpn-bot`), через `ALL` или через `User_Alias` (alias, не определённый в том же файле,
  считается достающим):

  ```
      vpn-bot: vpn-bot ALL=(ALL) NOPASSWD: ALL
  [deploy][FAIL] /etc/sudoers.d/<file> gives a project service user (vpn-bot hysteria mtproxy) NOPASSWD: ALL (above) — remove that grant
  ```

- такой же грант любому другому аккаунту (собственному админу оператора, `ubuntu` от
  cloud-init) — решение оператора: `WARN`, деплой идёт дальше:

  ```
  [deploy][WARN] /etc/sudoers.d/<file> contains a NOPASSWD: ALL grant for an account that is not a service user of the project — the operator's decision, not fatal (Z08-021)
  ```

Файлы, в имени которых есть `.` или которые заканчиваются на `~`, инертны (sudo их игнорирует)
и понижаются до `WARN` — но одно переименование делает их активными, поэтому их всё равно
помечают. Запустить аудит read-only, без мутаций, можно так:
`PHASE1_ONLY=1 sudo scripts/deploy.sh`. `scripts/vpn-bot-host-check` тоже показывает каждую
строку `NOPASSWD: ALL` как `WARN`.

Шаги ниже убирают грант cloud-init. Деплой на нём больше не останавливается, но root без
пароля для аккаунта, который может войти, всё равно стоит убрать.

### cloud-init пишет `90-cloud-init-users`

На образах, провижёненных cloud-init, `/etc/sudoers.d/90-cloud-init-users` обычно содержит:

```
ubuntu ALL=(ALL) NOPASSWD:ALL
```

cloud-init **пересоздаёт этот файл каждый раз, когда на загрузке отрабатывает его модуль
`users-groups`** — при репровизе или на первой загрузке после очистки состояния cloud-init.
Поэтому даже после удаления переразвёрнутый хост вернёт файл: это ожидаемое поведение, а не
регрессия, и аудит справедливо снова упадёт, пока удаление не применят повторно. На статичном,
давно провижёненном VDS, который не переразворачивают, шаги ниже делают удаление устойчивым.

### 1. Докажите, что грант инертен, до удаления

Грант `ubuntu` эксплуатируем только если под `ubuntu` реально можно войти. Докажите, что
нельзя:

```bash
# Пароль должен быть заблокирован ("L"). "P"/"NP" — пригодный (или пустой!) пароль.
sudo passwd -S ubuntu

# authorized_keys должен быть пустым (0 байт) или отсутствовать — без ключей вход по ключу невозможен.
sudo stat -c '%s %n' /home/ubuntu/.ssh/authorized_keys 2>/dev/null || echo "no authorized_keys"

# sshd не должен принимать пароли и не должен брать ключи из неожиданного места.
sudo sshd -T | grep -E '^(passwordauthentication|kbdinteractiveauthentication|challengeresponseauthentication|authorizedkeysfile|authorizedkeyscommand)\b'

# Shell (информативно): nologin/false shell сам по себе доказывает невозможность интерактивного входа.
getent passwd ubuntu
```

Грант **инертен**, когда *либо* shell аккаунта — `nologin`/`false`, *либо* одновременно
выполняется всё: пароль заблокирован (`passwd -S` → `L`), `passwordauthentication no` и
keyboard-interactive/challenge-response выключены, `authorizedkeysfile` указывает только на
пустой/отсутствующий `~/.ssh/authorized_keys`, и нет `authorizedkeyscommand`, подающего ключи
откуда-то ещё. Если хоть одна проверка не прошла (пригодный/пустой пароль, непустой
`authorized_keys`, ключи из другого пути, включён password auth) — считайте грант **живым** и
сначала закройте путь входа (`sudo passwd -l ubuntu`, отключить password auth, убрать лишние
ключи).

### 2. Удалите грант

Бот работает под root, поэтому грант `ubuntu` не нужен независимо от того, инертен он или нет:

```bash
sudo rm -f /etc/sudoers.d/90-cloud-init-users
sudo visudo -c                          # оставшийся набор sudoers по-прежнему валиден
PHASE1_ONLY=1 sudo scripts/deploy.sh    # аудит снова зелёный
```

### 3. Не дайте cloud-init пересоздать файл

**Предпочтительно на статичном, уже провижёненном VDS — отключить cloud-init целиком:**

```bash
sudo touch /etc/cloud/cloud-init.disabled
```

При наличии этого флага cloud-init ничего не делает на последующих загрузках, поэтому и не
переписывает `90-cloud-init-users`. Компромисс: cloud-init тогда перестаёт применять **любую**
конфигурацию на загрузке (сидинг пользователей/SSH-ключей, сеть, mounts, growpart и т. д.). Для
хоста, который провижёнили один раз давно и теперь ведут вручную, это желаемое состояние —
у cloud-init не осталось работы, а его заморозка убирает целый класс сюрпризов на загрузке.
**Не** ставьте этот флаг на хосте, который переразворачивают, автоскейлят или который полагается
на cloud-init для сидинга сети/SSH.

**Если cloud-init нужно оставить, но отключить только его запись пользователей/sudo**, добавьте
drop-in вместо глобального выключателя:

```bash
sudo tee /etc/cloud/cloud.cfg.d/99-no-users-sudo.cfg >/dev/null <<'EOF'
# Оставить cloud-init активным, но запретить ему управлять пользователями и
# переписывать грант `ubuntu` NOPASSWD в /etc/sudoers.d/90-cloud-init-users.
users: []
disable_root: true
EOF
```

`users: []` не трогает существующий аккаунт `ubuntu`, но говорит cloud-init не управлять ни
одним пользователем, поэтому модуль `users-groups` больше не пишет файл sudoers. (Это заодно
прекращает сидинг SSH-ключей для cloud-пользователей — на хосте с ручным управлением это норма.)
После любого из изменений перезапустите `PHASE1_ONLY=1 sudo scripts/deploy.sh` и, если возможно,
разово перезагрузитесь, чтобы убедиться, что файл не вернулся.

> **Почему фатально только для сервисных пользователей.** Сервисный аккаунт (`vpn-bot`,
> `hysteria`, `mtproxy`) исполняет код, смотрящий в сеть: грант `NOPASSWD: ALL` превращает любую
> ошибку в нём в root. Собственный админский аккаунт оператора с тем же грантом — вопрос политики,
> который деплой оценить не может, поэтому он показывается и остаётся на решение оператора.

## Режим обслуживания (блокировка бота)

Суперадмин может из админ-панели перевести весь бот в обслуживание (🛠 *Обслуживание* → 🛠 *Режим обслуживания* → включить; выключение спрашивает подтверждение, так как уведомляет всех пользователей). Пока он включён, `MaintenanceModeMiddleware` отбрасывает каждый входящий апдейт от не-суперадминов и отвечает баннером обслуживания (на нажатие кнопки — всплывающим уведомлением: это простой текст не длиннее 200 символов, поэтому стандартный баннер там короче, а длинный собственный обрезается); полный доступ сохраняют только суперадмины из `ADMIN_IDS`. Свой баннер — одно текстовое сообщение, не команда, не длиннее 3500 символов; иначе бот спросит снова (или нажмите *Без текста (по умолчанию)*). Состояние сохраняется в таблице `maintenance_settings`, поэтому **переживает рестарт бота** — не забудьте выключить его из панели по завершении. Используйте как блокировку на уровне бота для безопасных правок БД или backend; она не зависит от systemd-юнита и от состояния backend DEGRADED (которое гейтит один backend, а не весь бот).

## Панель статуса сервера

Раздел статуса сервера в админ-панели показывает снимок в реальном времени (CPU, диск, сеть, онлайн-клиенты). Переключатель суперадмина включает детальный вид; выбор сохраняется в `server_status_settings.detailed_enabled`. Это read-only панель наблюдения, она никогда не меняет состояние backend.

Экран (📊 Мониторинг → статус сервера) обновляется сам каждые 3 с, пока он на экране, — без
ограничения по времени. Цикл обновления заканчивается, когда суперадмин с экрана ушёл: любая другая
кнопка (этого или другого сообщения) или любое сообщение боту, сообщение удалено или его больше нельзя
редактировать (бот заблокирован и т. п.), роль снята, бот остановлен или перезапущен (цикл — задача
процесса бота; после рестарта сообщение просто перестаёт обновляться). На одно сообщение — один цикл:
повторное открытие заменяет старый. Flood control Telegram (429) выжидается ровно на названный
`retry_after`, и цикл продолжает работу; «message is not modified» ошибкой не считается.

## Backup

Сделайте резервную копию как минимум этих файлов перед деплоями, миграциями и ручными правками
backend:

```bash
sudo install -m 700 -d /root/vpn-service-backups
sudo tar --xattrs --acls -czf /root/vpn-service-backups/vpn-service-$(date -u +%Y%m%dT%H%M%SZ).tar.gz \
  /opt/vpn-service/.env \
  /opt/vpn-service/data/vpn.db \
  /usr/local/etc/xray/config.json \
  /etc/amnezia/amneziawg/awg0.conf \
  /etc/hysteria/config.yaml \
  /etc/mtproxy
sudo chmod 600 /root/vpn-service-backups/vpn-service-*.tar.gz
```

При включённом Hysteria2 держите `/etc/hysteria/config.yaml` в списке — в нём незаменимые
секреты TLS/trafficStats (тот же файл, что сохраняет офсайтовый бандл
восстановления); на развёртываниях без Hysteria2 уберите строку, чтобы `tar` не ругался на
отсутствующий путь. Включайте `/opt/vpn-service/logs` только если логи нужны для анализа
инцидентов. Все backup
конфиденциальны: могут содержать токены Telegram, VPN-ключи, Xray UUID, AWG private/preshared
keys и серверные endpoints.

## Restore

```bash
sudo systemctl stop vpn-bot
sudo tar --no-overwrite-dir -xzf /root/vpn-service-backups/<backup>.tar.gz -C /
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo awg-quick strip /etc/amnezia/amneziawg/awg0.conf >/dev/null
cd /opt/vpn-service
sudo install -o vpn-bot -g vpn-bot -m 0700 -d /opt/vpn-service/data /opt/vpn-service/logs
sudo chown -R vpn-bot:vpn-bot /opt/vpn-service/data /opt/vpn-service/logs
python deploy/check-nonroot-helper-mode.py
sudo systemctl start vpn-bot
sudo systemctl status vpn-bot
sudo journalctl -u vpn-bot -n 100 --no-pager
```

Если `awg-quick` недоступен, но на сервере используется `wg-quick`, запустите эквивалентную
проверку `wg-quick strip`. Не запускайте `awg set`, `wg set`, `systemctl restart xray` и другие
команды, изменяющие runtime, пока конфиги не прошли read-only проверки.

### Зачем в каждом restore стоит `--no-overwrite-dir`

`--no-overwrite-dir` выше — **несущий флаг, а не косметика**. Он говорит `tar` сохранять
метаданные уже существующих каталогов; без него root-овый `tar -p -xzf … -C /` применяет
режим члена архива `./` к **самому** `/`.

Это подтверждённая первопричина аварии 2026-07-29. Архив, записанный предыдущим деплоем,
собирался в каталоге от `mktemp -d` (режим `0700` by design), поэтому содержал:

```
drwx------ root/root       0  ./                            <- режим staging-каталога, 0700
drwxr-xr-x root/root       0  ./opt/vpn-service/data/
-rw-r--r-- root/root  602112  ./opt/vpn-service/data/vpn.db
```

Распаковка такого архива в `/` выполнила `chmod 700 /`, и все не-root юниты немедленно упали с
`status=200/CHDIR`. Та же распаковка восстановила `vpn.db` как `root:root 0644` —
world-readable секреты плюс root-овые WAL-сайдкары при следующем открытии (см. следующий раздел).

`scripts/deploy.sh` защищает это в трёх независимых местах:

1. архив корректен в источнике — staging-каталог создаётся явно с `0755`, каталог data —
   `0700`, снапшот `vpn.db` до архивации получает владельца `vpn-bot` и режим `0600`;
2. распаковка в rollback идёт через одну функцию, несущую `--no-overwrite-dir`;
3. после любого restore канарейка перепроверяет, что others по-прежнему может проходить `/` и
   все родительские каталоги data, а у data и `vpn.db*` ожидаемые режим и владелец.
   Несовпадение — громкая ошибка с точным путём, фактическим и ожидаемым значением.

**Архивы, записанные до этого исправления, всё ещё содержат член `./` с режимом `0700` —
никогда не распаковывайте их без флага.** Если restore уже снял traverse-бит с `/`, все
не-root юниты лежат, и ремонт такой:

```bash
sudo chmod 0755 /
sudo systemctl start vpn-bot vpnbot-hy2-auth vpn-bot-subscription
```

## Владение общей WAL-БД (`vpn-bot-db-perms`)

`vpn.db` и её `-wal`/`-shm` принадлежат `vpn-bot` (подробно — в английской версии,
[Shared-WAL DB ownership](operations.md#shared-wal-db-ownership-vpn-bot-db-perms)). Каталог данных
принадлежит `vpn-bot`, поэтому всё, что работает от `vpn-bot` (в том числе публичный эндпоинт
подписки), может подменить `vpn.db`, sidecar или сам каталог на symlink
(`vpn.db-wal -> /etc/sudoers.d/x`). `chown`/`chmod` от root прошёл бы по такой ссылке и отдал бы
её цель `vpn-bot`. Поэтому ни хелпер, ни `scripts/deploy.sh` так не делают: `fix_db_perms` деплоя
(починка владельца при откате) вызывает тот же хелпер. Он сначала проверяет **все** цели и при
symlink среди них **отказывает с кодом 2, ничего не меняя**; владельца меняет через `chown -h`
(ссылка, подставленная после проверки, меняет владельца только себе, не цели), а режим —
**от имени владельца** через `setpriv` (util-linux, есть во всех поддерживаемых Ubuntu/Debian;
на хосте без него шаг падает, а не делает chmod от root). При отказе откат деплоя
останавливается на шаге владельца с `vpn-bot-db-perms refused or failed`, цель ссылки не
тронута: удалите ссылку (`sudo find /opt/vpn-service/data -type l -ls`, затем `sudo rm`;
настоящий файл вернёт следующий деплой или бэкап) и повторите деплой.

## Офсайтовый бэкап: покрытие и бандл восстановления

> **Чтобы восстановить или перенести сервер — полный снимок** (`vpnbot_full_*.tar.gz.enc`,
> `OFFSITE_BACKUP_INCLUDE_FULL`): один версионированный, проверяемый артефакт, который «🧙 Мастер → 💾 Бэкап
> и восстановление → ♻️ Восстановить из бэкапа» раскладывает на свежую установку — без CLI, кроме
> install.sh ([backup-restore.ru.md](backup-restore.ru.md)). Три артефакта ниже — для чтения руками.

Плановый офсайтовый бэкап (`OFFSITE_BACKUP_ENCRYPTION_KEY`) отправляет админам в Telegram три
зашифрованных документа:

- `vpnbot_backup_*.db.enc` — полный снимок SQLite (пользователи, ключи, proxy-доступы, статистика, настройки). Per-client данные пере-применяются в конфиги при старте.
- `vpnbot_recovery_*.tar.gz.enc` — **бандл восстановления** (при `OFFSITE_BACKUP_INCLUDE_CONFIGS=true`): `.env`, Xray `config.json` (REALITY private key + shortIds), AWG `.conf` (interface private key), managed-секреты MTProto, конфиг WARP и (когда включён Hysteria2) `config.yaml` hysteria-server. Это незаменимые серверные секреты, которых **нет** в БД — без них пересозданный сервер выдаст новые пары ключей и сломает все ранее выданные конфиги. Недоступные/отсутствующие файлы пропускаются и фиксируются в `MANIFEST.json`.
- `vpnbot_system_*.tar.gz.enc` — **системный бандл** (при `OFFSITE_BACKUP_INCLUDE_SYSTEM=true`): состояние самого хоста, которого не было ни в одном из двух артефактов выше. Список путей — `OFFSITE_BACKUP_SYSTEM_PATHS` (по умолчанию `DEFAULT_OFFSITE_SYSTEM_PATHS` в `config/settings.py`), плюс `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS` для путей, специфичных для хоста. Каталоги обходятся рекурсивно; что обход не берёт — [ниже](#что-системный-бандл-не-берёт).

Все три шифруются **одним** `OFFSITE_BACKUP_ENCRYPTION_KEY` и подчиняются одному и тому же
30-дневному TTL расшифровки (`BACKUP_MAX_AGE_DAYS`). Отправка независимая: сбой одного артефакта
не подавляет остальные, а якорь расписания (`schema_meta.last_offsite_backup`) двигает только
снимок БД.

### Что именно закрывает системный бандл

| Что | Почему без него не восстановиться |
|---|---|
| `/root/.acme.sh` | `account.conf` хранит токен DNS-API. Без него сертификат **никогда** больше не перевыпустить: через 90 дней умирает TLS у Hysteria2 и у nginx-заглушки, на которую смотрит REALITY. |
| `/etc/vpn-bot`, `/etc/hysteria` | Живые cert/key, `warp-split.list` и его kill-флаг, зеркало `masq/` заглушки. |
| `/etc/nginx/conf.d`, `nginx.conf` | В репозитории нет ни одного шаблона nginx — оба loopback-блока существуют только на хосте. |
| `/etc/danted.conf` | `external:` — то, что заводит SOCKS5 в тоннель; шаблоны в `deploy/` это примеры, а не живой файл. |
| `/etc/sysctl.d`, `/etc/sysctl.conf` | `rp_filter=2`, без которого source-based routing в таблицу WARP не работает. Плюс forwarding, BBR, буферы. |
| `/etc/ufw/*`, `/etc/fail2ban/jail.local` | Пользовательские правила и политика для forwarded-трафика. |
| `/etc/ssh` | `sshd_config`, `sshd_config.d/`, публичные host-ключи. **Приватные host-ключи исключены намеренно** и помечены в манифесте как `excluded_by_policy`. |
| `/etc/systemd` | Юниты **и симлинки включения** в `*.wants` — часть юнитов не существует ни в одной другой копии, — а также `journald.conf`, `network/` и все каталоги drop-in'ов `*.conf.d` (`journald.conf.d/`, `networkd.conf.d/`: managed host state, см. [host-state.ru.md](host-state.ru.md)). Каталог целиком, чтобы появившийся позже каталог drop-in'ов попадал в бандл без правки кода. |
| `/var/spool/cron/crontabs`, `/etc/cron.d` | Crontab'ы всех пользователей и системные cron-задания. На эталонном хосте строка есть только в crontab root: renew acme.sh `--cron`. |
| `/etc/logrotate.d` | Правила ротации логов, включая repo-managed правило `xray` (`copytruncate`). |
| `/etc/sudoers.d` | Правила sudo, на которых работает non-root helper mode. Секретов нет: это набор правил, а не `/etc/shadow`. |
| `/var/www` | Сайт-приманка REALITY (`DECOY_ROOT`, обычно `/var/www/<site>`). selfsteal отдаёт ровно эти байты, поэтому восстановленная приманка должна совпасть байт в байт. Она во встроенном списке, а не только в `OFFSITE_BACKUP_SYSTEM_EXTRA_PATHS`, где одна забытая переменная — тихая дыра; `_EXTRA_PATHS` остаётся для приманки вне `/var/www`. |
| `/etc/passwd`, `/etc/group` | Правила firewall матчат трафик по **числовому** uid (`--uid-owner`). Хост с другими UID молча погонит трафик не туда. `/etc/shadow` не включается. |
| `/etc/amnezia`, `/usr/local/sbin`, `/etc/apt/sources.list.d` | `out-warp-routes.list`, живые копии helper-скриптов (часть разошлась с шаблонами) и PPA, из которого собирается DKMS-модуль. |

Что бандл **не** закрывает по замыслу: бинарники (`/usr/local/bin/{xray,hysteria,wgcf}` — переустанавливаются),
DKMS-сборка модуля amneziawg, приватные SSH host-ключи и идентичность хоста (MAC/IP в `/etc/netplan`
кладутся как справка, а не для восстановления на другое железо).

### Что системный бандл не берёт

Внутри обходимых путей часть записей исключается политикой:

| Исключено | Почему | Настраивается |
|---|---|---|
| `ssh_host_*_key` (по имени файла) | Приватные host-ключи SSH: с одним расшифрованным бандлом кто угодно сможет выдать себя за хост, а пересобранный хост всё равно генерирует новые ключи. | **нет** — жёсткая политика, `OFFSITE_BACKUP_SYSTEM_EXCLUDE` её не отключает |
| `*.bak`, `*.bak.*`, `*.bak-*`, `*.bak[0-9]*` | Копии конфигов: собственные `config.json.<stamp>.<ns>.<token>.bak` бота (новейшие `XRAY_CONFIG_BACKUP_KEEP`, по умолчанию 10; `awg0.conf.*.bak` — до `CONFIG_BACKUP_KEEP_LAST`, 20), `config.yaml.bak.<stamp>` от `install-config.sh` (новейшие `HYSTERIA_CONFIG_BACKUP_KEEP`, по умолчанию 3), `<name>.<ns>.bak` корневых хелперов для `config.json`, `awg0.conf`, `managed-secrets.json` и `mtproxy.env` (режим хелперов; новейшие 10 каждого, число фиксированное — [deploy/helpers/README.md](../deploy/helpers/README.md#backup-retention)), ручные `cert.pem.selfsigned.bak`, `config.yaml.bak443`, `config.json.bak-<дата>`. Живой конфиг уже есть в этом бандле или в бандле восстановления, а в `/etc/amnezia` каждая копия — ещё одна копия приватных ключей AWG. | да |
| `/root/.acme.sh/dnsapi/*`, `deploy/*`, `notify/*` | Около 276 собственных hook-скриптов acme.sh; установка acme.sh возвращает их. `account.conf` (токен DNS-API) и выпущенные сертификаты остаются в бандле. | да |

Настраиваемый список — `DEFAULT_OFFSITE_SYSTEM_EXCLUDE` в `config/settings.py`.
`OFFSITE_BACKUP_SYSTEM_EXCLUDE` его заменяет (пусто — встроенный список; шаблон, который ничему
не соответствует, например `/nonexistent/*`, его отключает), `OFFSITE_BACKUP_SYSTEM_EXCLUDE_EXTRA`
дополняет — см. [configuration.ru.md](configuration.ru.md).

- Каждый шаблон сравнивается через `fnmatch` с **полным путём** записи, и `*` захватывает `/`:
  `*.bak-*` ловит и все файлы внутри каталога `nginx.bak-2026/`. Шаблон должен быть абсолютным
  или начинаться с `*`, иначе бот не стартует.
- Симлинк сравнивается по пути самой ссылки, а не цели.
- Исключённая запись всё равно перечислена в `MANIFEST.json` — `included: false`,
  `reason: "excluded_by_policy"`, без содержимого — и не учитывается в лимитах размера.

> `ProtectHome=` в юните должен быть `read-only`, а не `true`. При `true` systemd маскирует `/root`
> пустым tmpfs, и `/root/.acme.sh` с `/root/.ssh/authorized_keys` попадают в `MANIFEST.json` как
> пропущенные — бандл при этом выглядит здоровым. См. `deploy/vpn-bot.service`.

Восстановление из бандла на чистом сервере:

```bash
# Расшифровка (KEY = OFFSITE_BACKUP_ENCRYPTION_KEY, хранится ОТДЕЛЬНО от бандла):
python -c "from cryptography.fernet import Fernet; open('recovery.tar.gz','wb').write(Fernet(b'KEY').decrypt(open('vpnbot_recovery_*.tar.gz.enc','rb').read()))"
tar xzf recovery.tar.gz            # MANIFEST.json содержит исходный абсолютный путь каждого файла
# Тот же ключ и та же процедура для vpnbot_system_*.tar.gz.enc.
# Разложите файлы по путям из MANIFEST, восстановите снимок .db.enc, проверьте
# конфиги (см. «Restore» выше) и запустите vpn-bot — отработает реконсиляция.
```

**Проверяйте `summary` в `MANIFEST.json` после каждого бэкапа.** Недоступный источник только
пропускается и пишется в лог как warning — доставка при этом успешна, и бандл с деградировавшим
покрытием выглядит точно так же, как полный. Блок `summary` системного бандла
(`files_included` / `files_skipped` / `symlinks` / `skipped_by_reason` / `bytes_included` /
`truncated`) существует именно для того, чтобы это была проверка в один взгляд.
`skipped_by_reason` считает каждую невзятую запись по причине, например
`{"FileNotFoundError": 2, "excluded_by_policy": 318}`: `excluded_by_policy` — то, что политика
выше отрезала намеренно, а всё остальное там — потерянное покрытие. `symlinks` — число записанных
ссылок. `truncated: true` означает, что сработал лимит размера и часть файлов не попала внутрь.

Так как бандл содержит `.env` (а в нём — сам `OFFSITE_BACKUP_ENCRYPTION_KEY`), храните ключ в
отдельном секрет-хранилище, иначе бандл нечем будет расшифровать. По той же причине системный
бандл нужно считать секретом первого класса: в нём лежат приватные ключи TLS и токен DNS-API.

## Firewall и открытые порты

UFW основного сервера вычисляется, а не набирается руками: `scripts/vpn-bot-ufw-apply` открывает
публичный порт каждого протокола, который включён в `.env` и не удалён с сервера, — Xray `443/tcp`,
`ListenPort/udp` AWG и route-правило его клиентов, Hysteria2 `HYSTERIA2_PORT/udp`, SOCKS5, endpoint
подписки, MTProto, — плюс `SSH_PORT` и `deploy/host/ufw/extra.list`, и закрывает то, чего в наборе
больше нет ([host-state.ru.md](host-state.ru.md#фаервол-ufw)). Его запускает деплой, а также бот при
включении и удалении протокола. Никогда не `ufw allow` руками: правило, которое не принадлежит ни
модулю, ни ssh, кладётся в `extra.list`.

- Эндпоинт `hy2_auth` (`HYSTERIA2_AUTH_LISTEN`) и Traffic Stats API Hysteria2
  (`HYSTERIA2_STATS_LISTEN`) держите только на loopback, а `XRAY_STATS_SERVER` — на localhost,
  например `127.0.0.1:<port>`. Никогда не открывайте Xray stats API в интернет. Проверка слушателей
  в деплое падает на публичном TCP-слушателе, которого набор не разрешает и не объявляет закрытым
  (`main|closed <port>/tcp|<почему>` в `extra.list`).
- Политика routed не меняется никогда: AWG-клиенты выходят в интернет через своё route-правило.

Примеры read-only проверок:

```bash
sudo ufw status verbose
sudo ss -tulnp
```

## Read-only health checks

```bash
sudo systemctl status vpn-bot --no-pager
sudo systemctl status xray --no-pager
sudo systemctl status danted --no-pager
sudo ss -tlnp | grep 31337
sudo systemctl status mtproxy --no-pager
sudo ss -tlnp | grep 8443
sudo systemctl status hysteria-server vpnbot-hy2-auth --no-pager   # если включён Hysteria2
sudo ss -ulnp | grep :443                                          # публичный UDP-порт Hysteria2
curl -s http://127.0.0.1:8444/healthz                              # liveness hy2_auth (loopback)
sudo systemctl status vpn-bot-subscription --no-pager              # если развёрнут эндпоинт подписки
sudo ss -tlnp | grep -E '8445|2096'                                # его loopback- и публичный HTTPS-порт
curl -si http://127.0.0.1:8445/sub/not-a-real-token | head -1       # ожидаем 404 (см. docs/subscription.ru.md)
sudo journalctl -u vpn-bot -n 100 --no-pager
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo awg show
sudo awg-quick strip /etc/amnezia/amneziawg/awg0.conf >/dev/null
sqlite3 /opt/vpn-service/data/vpn.db "PRAGMA quick_check; SELECT status, key_type, COUNT(*) FROM vpn_keys GROUP BY status, key_type;"
```

Если `XRAY_STATS_SERVER` настроен локально, запрашивайте его только с сервера или localhost.
После операций create/revoke/delete убедитесь, что статусы в DB бота, клиенты в Xray config,
peers в AWG config и AWG runtime peers согласованы.

## Восстановление из degraded

Бот помечает backend как DEGRADED, когда сверка или post-apply компенсация не могут подтвердить,
что SQLite и серверный runtime безопасно изменять автоматически. DEGRADED специфичен для каждого
backend — остальные продолжают работать, если они не DEGRADED.

### Восстановление после деградации Xray

Xray DEGRADED блокирует только Xray create/revoke/delete/manual reconcile. AWG, SOCKS5 и MTProto
продолжают работать, если не деградированы отдельно.

```bash
sudo systemctl status xray --no-pager
sudo xray run -test -config /usr/local/etc/xray/config.json
sudo jq '[.inbounds[]?.settings.clients[]? | {email}]' /usr/local/etc/xray/config.json
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, key_type, COUNT(*) FROM vpn_keys WHERE key_type='xray' GROUP BY status, key_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Проверьте ручных клиентов/orphan-записи, неудачные pending-статусы и синтаксис конфига.
Восстановите из backup или удалите только подтверждённые bot-managed расхождения, затем
перезапустите `vpn-bot` и повторно откройте диагностику backend.

### Восстановление после деградации AWG

AWG DEGRADED блокирует только AWG create/revoke/delete/manual reconcile. Xray, SOCKS5 и MTProto
продолжают работать.

```bash
sudo systemctl status awg-quick@awg0 --no-pager
sudo awg show
sudo awk '/^# vpn-bot key_id=|^PublicKey =|^AllowedIPs =/{print}' /etc/amnezia/amneziawg/awg0.conf
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, key_type, COUNT(*) FROM vpn_keys WHERE key_type='awg' GROUP BY status, key_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Не выводите AWG private keys или preshared keys в тикеты/чаты. Сравнивайте только public
keys/client IP, исправляйте подтверждённые расхождения из backup или вручную, затем
перезапустите `vpn-bot`.

### Восстановление после деградации SOCKS5

SOCKS5 DEGRADED блокирует только SOCKS5 issue/revoke/delete. Xray, AWG и MTProto продолжают
работать.

```bash
sudo systemctl status danted --no-pager
getent passwd | awk -F: '$1 ~ /^vpn_socks_/ {print $1}'
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, access_type, COUNT(*) FROM proxy_accesses WHERE access_type='socks5' GROUP BY status, access_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Убедитесь, что каждый управляемый Linux-пользователь начинается с `SOCKS5_LOGIN_PREFIX`; не
выводите SOCKS5-пароли. Блокируйте/удаляйте только подтверждённых bot-managed «посторонних»
пользователей, восстановите SQLite из backup при необходимости, затем перезапустите `vpn-bot`.

### Восстановление после деградации MTProto

MTProto DEGRADED блокирует только MTProto issue/revoke/delete. Xray, AWG и SOCKS5 продолжают
работать.

```bash
sudo systemctl status mtproxy --no-pager
sudo jq '{secret_count: (.secrets | length), fingerprints: [.secrets[]?.fingerprint]}' /etc/mtproxy/vpn-bot/managed-secrets.json
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, access_type, COUNT(*) FROM proxy_accesses WHERE access_type='mtproto' GROUP BY status, access_type;"
sudo journalctl -u vpn-bot -n 150 --no-pager
```

Не выводите сырые MTProto-секреты. В static-режиме per-user server-side revoke невозможен;
ротируйте `MTPROTO_SECRET`, если нужно инвалидировать скопированный общий секрет. В managed mode
сравнивайте счётчики/fingerprints, восстановите managed-файлы из `/etc/mtproxy/vpn-bot/backups`
при необходимости, перезапустите `mtproxy`, затем `vpn-bot`.

### Health и восстановление Hysteria2

В отличие от Xray/AWG/SOCKS5/MTProto, отметка Hysteria2 `DEGRADED` — **информационная и никогда
не блокирует** выдачу/отзыв ключей: issuance/revocation Hysteria2 — это чистые записи в `vpn.db`
без apply-шага, гейтить нечего. Запись `Hysteria2: OK/DEGRADED` отражает только **liveness data
plane**: фоновый цикл опрашивает эндпоинт `hy2_auth` `GET /healthz` каждые
`HYSTERIA2_HEALTH_INTERVAL` секунд. Поэтому `DEGRADED` означает «data plane авторизации handshake
недоступен», т.е. новые handshake отклоняются, хотя строки ключей в БД целы.

```bash
sudo systemctl status vpnbot-hy2-auth --no-pager        # loopback-эндпоинт авторизации handshake
sudo systemctl status hysteria-server --no-pager         # собственно data plane Hysteria2
curl -s http://127.0.0.1:8444/healthz                    # 200 {"ok":true}, когда vpn.db читается
sudo journalctl -u vpnbot-hy2-auth -n 100 --no-pager    # ошибки БД логируются здесь на ERROR
sqlite3 /opt/vpn-service/data/vpn.db "SELECT status, COUNT(*) FROM vpn_keys WHERE key_type='hysteria2' GROUP BY status;"
```

Восстановление — на уровне сервиса, а не сверки конфигов: верните `vpnbot-hy2-auth` (и при
необходимости `hysteria-server`) в active — эндпоинт читает **живую** базу, поэтому после
восстановления отзывы/выдачи применяются на следующем handshake без перезапуска data plane. Если
`GET /healthz` вернул `503`, эндпоинт не может прочитать `vpn.db` (locked/corrupt или отсутствует
WAL-грант `ReadWritePaths` — см. [Развёртывание → Hysteria2 data plane](deployment.ru.md#hysteria2-data-plane-эндпоинт-hy2_auth));
сначала почините доступ к базе. Per-key трафик, счётчик онлайна и revoke-`/kick` дополнительно
требуют Traffic Stats API (`HYSTERIA2_STATS_SECRET`); без него они остаются пустыми, но на
авторизацию handshake и на health-запись не влияют.

## Rollback после неудачного деплоя

> ⚠️ **Сначала сделайте backup.** Всегда создавайте резервную копию перед откатом кода (см.
> [Backup](#backup)). Откат кода не откатывает runtime-состояние — SQLite, конфиги Xray и AWG
> требуют отдельного восстановления, если деплой их изменил.

> **Автоматический деплой (`scripts/deploy.sh`).** Скрипт деплоя сам выполняет откат при
> провале любой проверки, восстанавливая код, venv, БД, конфиги и unit. Два важных момента:
> он восстанавливает снапшот БД, снятый *до* запуска нового кода, поэтому записи, сделанные
> пока новый бот был жив в окне post-start health-check, теряются; и он выполняет деплой
> только в рамках той же модели привилегий (смена модели закрыта за `ALLOW_MODEL_SWITCH=1` и
> требует предварительной миграции хоста — см. раздел Deploy в [README](../README.md)). Шаги
> ниже — для ручного отката, когда вы не используете скрипт.
>
> **Sidecar тоже откатываются.** Rollback восстанавливает дерево на `PREV_SHA` (на локальной
> `main`), venv и БД, запускает `vpn-bot`, а затем перезапускает каждый
> [sidecar-юнит](#деплой-перезапускает-и-sidecar-юниты), который деплой успел перезапустить, —
> ни один не остаётся на новом коде. Юнит, который не поднялся, назван в `ROLLBACK REPORT` вместе
> с командой для ручного рестарта.

> **Health poll.** После `systemctl start` бот должен стать `active` за `HEALTH_TIMEOUT`
> (60 с), затем **оставаться** `active` без единого рестарта `HEALTH_SETTLE` (15 с, опрос каждые
> 2 с — дольше, чем `RestartSec=5` юнита), затем дойти до схемы задеплоенного кода за
> `SCHEMA_WAIT_TIMEOUT` (60 с) без crash-loop. Окно устойчивости ловит сборку, которая падает
> сразу при старте: при `Type=simple` `is-active` истинно уже после fork, до того как `main.py`
> что-либо импортировал, а у деплоя без миграции нет ожидания схемы, в котором падение было бы
> видно. Провал любой из трёх проверок — откат; последние строки журнала юнита — в логе деплоя.

**Шаг 1 — остановите сервис и создайте backup runtime-состояния:**

```bash
sudo systemctl stop vpn-bot
sudo tar --xattrs --acls -czf /root/vpn-service-backups/pre-rollback-$(date -u +%Y%m%dT%H%M%SZ).tar.gz \
  /opt/vpn-service/.env \
  /opt/vpn-service/data/vpn.db \
  /usr/local/etc/xray/config.json \
  /etc/amnezia/amneziawg/awg0.conf
sudo chmod 600 /root/vpn-service-backups/pre-rollback-*.tar.gz
```

**Шаг 2 — откатите код:**

```bash
cd /opt/vpn-service
git log --oneline -5
git checkout -f -B main <previous_commit>
.venv/bin/pip install --require-hashes -r constraints-hashed.txt
```

`git checkout -f -B main` отбрасывает все локальные изменения кода на сервере, как
`git reset --hard`, и оставляет дерево на локальной `main`, как это делает деплой. Используйте
только для отката нежелательного деплоя.

> **`init_db.py` только для чистых установок.** НЕ запускайте `init_db.py` при откате — он
> требует `BOT_TOKEN`/`ADMIN_IDS` и попытается применить прямые миграции к существующей базе.
> Бот сам применяет схему при старте; если предыдущая версия совместима по схеме, достаточно
> перезапустить сервис.

**Шаг 3 — восстановите runtime-состояние из backup, если деплой его изменил:**

```bash
# Восстановить SQLite DB
sudo cp /root/vpn-service-backups/<backup>.tar.gz /tmp/
sudo tar --no-overwrite-dir -xzf /tmp/<backup>.tar.gz -C / opt/vpn-service/data/vpn.db

# Восстановить конфиг Xray и проверить
sudo tar --no-overwrite-dir -xzf /tmp/<backup>.tar.gz -C / usr/local/etc/xray/config.json
sudo xray run -test -config /usr/local/etc/xray/config.json

# Восстановить конфиг AWG
sudo tar --no-overwrite-dir -xzf /tmp/<backup>.tar.gz -C / etc/amnezia/amneziawg/awg0.conf
```

**Шаг 4 — запустите и проверьте:**

```bash
sudo systemctl start vpn-bot
sudo systemctl status vpn-bot
sudo journalctl -u vpn-bot -n 100 --no-pager
```

## Обслуживание — обновление с GitHub

```bash
cd /opt/vpn-service
sudo git pull --ff-only
sudo /opt/vpn-service/.venv/bin/pip install --require-hashes -r constraints-hashed.txt
python deploy/check-nonroot-helper-mode.py
sudo systemctl restart vpn-bot
# Sidecar работают на том же дереве из своих юнитов и держат код в памяти.
# `scripts/redeploy.sh` перезапускает их сам; этот ручной путь — нет, поэтому делаем здесь:
# пропустите шаг — и эндпоинты продолжат отдавать код, который вы только что заменили.
sudo systemctl restart vpn-bot-subscription vpnbot-hy2-auth   # только те, что есть на хосте
python deploy/check-nonroot-helper-mode.py
```

**Предпочитайте `scripts/redeploy.sh` этому ручному пути.** Он проверяет, делает бэкап,
откатывается при провале проверки и перезапускает каждый активный
[sidecar-юнит](#деплой-перезапускает-и-sidecar-юниты) — ручной путь выше не делает ничего из
этого.

**Managed MTProto: wrapper на ручном пути.** `git pull` выше обновляет tracked-источник
`deploy/run-mtproxy-managed`, но systemd реально запускает установленную runtime-копию по пути
`/opt/vpn-service/scripts/run-mtproxy-managed` (`MTPROTO_MANAGED_WRAPPER_PATH`) —
gitignore-артефакт установки, который `git pull`/`git reset` не трогают. `scripts/deploy.sh` его
обновляет (запись `OUT_OF_REPO_HELPERS`: атомарная установка, рестарт `mtproxy`, если тот
работал, возврат старой копии при откате), так что с `scripts/redeploy.sh` делать ничего не
нужно. Только на этом ручном пути переустановите его сами, иначе прокси продолжит работать на
устаревшем wrapper'е:

```bash
# Переустановить managed-MTProto wrapper из обновлённого tracked-источника (root:root 0700).
sudo install -m 700 -o root -g root \
  deploy/run-mtproxy-managed /opt/vpn-service/scripts/run-mtproxy-managed
sudo systemctl restart mtproxy
sudo systemctl status mtproxy --no-pager
# Убедиться, что runtime-копия совпала с источником, а дерево осталось чистым:
sudo cmp deploy/run-mtproxy-managed /opt/vpn-service/scripts/run-mtproxy-managed \
  && echo "wrapper up to date"
git status --porcelain   # scripts/run-mtproxy-managed в gitignore -> не показывается
```

Не запускайте production DB-миграции от root против `/opt/vpn-service/data/vpn.db`. Сервис
инициализирует схему/миграции при запуске от `vpn-bot`; если нужно запустить `init_db.py`
вручную, делайте это с той же непривилегированной учётной записью и окружением, что и сервис.

## Ручная проверка на VDS после исправлений

На тестовом пользователе перед production:

1. Создайте один Xray-ключ, убедитесь, что он активен в DB и присутствует в конфиге Xray.
2. Отзовите и удалите Xray-ключ, убедитесь, что DB/config/runtime больше не дают доступ.
3. Создайте один AWG-ключ, убедитесь, что DB, `awg0.conf` и `awg show` согласованы.
4. Отзовите и удалите AWG-ключ, убедитесь, что peer удалён из config и runtime.
5. (Hysteria2, при `HYSTERIA2_ENABLED`) Создайте один Hysteria2-ключ, убедитесь, что он активен в БД (`key_type='hysteria2'`) и что свежий client handshake авторизуется — принятый handshake виден в `journalctl -u vpnbot-hy2-auth`.
6. Отзовите Hysteria2-ключ и убедитесь, что следующий handshake отклоняется **без перезапуска data plane** (эндпоинт `hy2_auth` читает живую БД). При включённом Traffic Stats API (`HYSTERIA2_STATS_SECRET`) убедитесь, что уже установленная сессия также рвётся best-effort `/kick`.
7. Откройте «Прокси» от одобренного тестового пользователя, выдайте SOCKS5 после подтверждения и убедитесь, что сообщение содержит Host, Port, Login, Password и URL.
8. Выдайте MTProto после подтверждения и убедитесь, что обычная Telegram-ссылка идёт перед `dd`-ссылкой.
9. В `MTPROTO_MODE=managed` выдайте MTProto пользователю A и запишите только несекретный fingerprint/count из статуса администратора.
10. Выдайте MTProto пользователю B и убедитесь, что статус показывает два активных managed MTProto access.
11. Заблокируйте или admin-revoke пользователя A, затем убедитесь, что managed secrets file больше не содержит fingerprint A, а fingerprint B остаётся активным.
12. Убедитесь, что Telegram MTProto-ссылка пользователя B работает после отзыва A.
13. Симулируйте неудачный apply на staging (например, временно направив `MTPROTO_SERVICE_NAME` на failing test unit или остановив проверку порта), затем revoke/issue и убедитесь, что rollback восстанавливает предыдущие managed secrets/env-файлы и `mtproxy` возвращается в active/listening.
14. В `MTPROTO_MODE=static` заблокируйте пользователя и убедитесь, что MTProto деактивирован только в SQLite.
15. Убедитесь, что логи бота и audit-вывод не содержат SOCKS5-паролей, `MTPROTO_SECRET` или сырых managed MTProto-секретов.
16. Проверьте `systemctl cat mtproxy`, `systemctl show mtproxy -p User -p Group -p ExecStart -p Environment` и `journalctl -u mtproxy -n 100 --no-pager` на отсутствие сырых MTProto-секретов.
17. Проверьте права managed-файлов:
    ```bash
    sudo stat -c '%U:%G %a %n' /opt/vpn-service/scripts/run-mtproxy-managed /etc/mtproxy/vpn-bot/managed-secrets.json /etc/mtproxy/vpn-bot/mtproxy.env
    sudo find /etc/mtproxy/vpn-bot/backups -maxdepth 2 -printf '%u:%g %m %p\n'
    ```
18. Отправьте объявление с одобренными, ожидающими и заблокированными тестовыми пользователями; его должны получить только одобренные пользователи и superadmin'ы.
