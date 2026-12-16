# CLAUDE.md — правила для агентов и людей, которые пишут код в vpnbot

Сначала прочитайте «Целевое железо»: почти каждое правило ниже следует из него.
Процесс (ветки, коммиты, гейты CI) — в [CONTRIBUTING.md](CONTRIBUTING.md); деплой — в
[docs/deployment.md](docs/deployment.md).

## Целевое железо (главное ограничение проекта)

- Главный сервер и relay: **1 vCPU, ~1 GB RAM (на главном 961 MiB) + 2 GB swap**, медленный
  диск. Рядом круглосуточно работают бот, xray, hysteria2, nginx, AmneziaWG/WARP,
  vpn-bot-subscription; свободной RAM обычно 200–330 MiB, часть уже в swap.
- Phase 1 деплоя (`scripts/deploy.sh`) гоняет **ВЕСЬ pytest одним процессом** (без xdist),
  от root, на этом же хосте, рядом с живым продом. Тест, рассчитанный на мощную машину, —
  это баг, даже если в CI он зелёный.
- Цена ошибки: 2026-12-04 тест с bytes-аргументом parametrize на 20 MiB без ids дал nodeid
  на 80 MB, pytest вырос до 2160 MB, ядро сделало глобальный OOM (мог погибнуть бот или
  xray), systemd остановил весь `vpn-bot-deploy.service`, бот показал «Шаг деплоя:
  неизвестен».

## Правила для рантайма

- Не читать целиком в память то, что читается потоком (архивы, бэкапы, логи, вывод
  subprocess); любое чтение внешних данных — с верхней границей.
- Кэши и очереди всегда с ограничением размера; никаких бесконечно растущих `dict`/`list`
  на уровне модуля.
- CPU-тяжёлую работу (сжатие, шифрование, хэши больших файлов) — не в event loop
  (`asyncio.to_thread` / отдельный процесс).
- Новая runtime-зависимость — только с обоснованием её веса (RSS при импорте) в описании PR.
- Не запускать с `-O` / `PYTHONOPTIMIZE`: `assert` в рантайм-коде — инварианты, `-O` их
  вырезает. Точки входа (`main.py`, `init_db.py`, `python -m subscription_server`,
  `python -m hy2_auth`) отказываются стартовать под ними (`utils/optimize_guard.py`), Phase 1
  deploy.sh отклоняет `PYTHONOPTIMIZE` в `.env`. Недоверенный ввод (callback_data, аргументы
  хелперов, IPC, данные из сети) проверяется явным `raise`, а не `assert`.

## Правила для тестов

- На import/collection не создавать данные больше ~1 MB: ни на уровне модуля, ни в
  аргументах `parametrize`. Большой payload — внутри теста, лучше на диске (sparse-файл
  через `truncate`), а не в RAM.
- У `parametrize` с bytes или большими объектами всегда явные ids
  (`pytest.param(..., id="too_large")`): без них аргумент через `repr()` попадает в nodeid.
  `tests/conftest.py` валит сборку, если nodeid длиннее `MAX_NODEID_LEN` (8192).
- Тест освобождает то, что создал; никаких накоплений между тестами (глобальные списки,
  кэши, незакрытые файлы и процессы).
- Phase 1 на одном CPU идёт ~15 мин: без лишних `sleep` и тяжёлых сценариев.
- Ни одного сетевого обращения за пределы loopback (сторож в `tests/conftest.py`, подробнее в
  CONTRIBUTING.md).

## Бюджет и проверка

- Текущие числа (замер `make test-rss`, Python 3.12, из detached worktree как в Phase 1):
  - f276748 (замер на сервере): сборка ~252 MB RSS, пик полного прогона ~432 MB (7203 passed);
  - 777d07e (main перед введением гейта, 4 CPU): сборка 255 MB, пик полного прогона 451 MB
    (7203 passed, 14 skipped, 16 мин 46 с).
- Бюджет: `PYTEST_RSS_BUDGET_MB = 550` в **Makefile — единственное место**; его читает и
  джоба CI `tests-host-like`, и локальная команда.
- Локальный замер — та же команда, что в CI:

  ```bash
  make test-rss
  ```

  Она запускает `python -m pytest -q -p no:cacheprovider` (команда Phase 1, один процесс)
  под `scripts/pytest_rss_gate.py`, печатает пик («Maximum resident set size», по
  `getrusage(RUSAGE_CHILDREN)`) и бюджет и падает, если пик больше бюджета.
- PR, заметно меняющий память (новые фикстуры, большие данные, новая зависимость), приводит
  в описании пик **ДО и ПОСЛЕ**. Бюджет поднимают только за обоснованный рост, с объяснением.
- **Жёсткий лимит в Phase 1** (подробно — [docs/deployment.md](docs/deployment.md), «The memory
  limit of the Phase 1 tests»): каждый pytest Phase 1 (сборка, полный прогон, повтор) идёт во
  временном systemd scope с `MemoryMax=640M` и `MemorySwapMax=512M` (knobs
  `PHASE1_TEST_MEMORY_MAX` / `PHASE1_TEST_SWAP_MAX` в ENVIRONMENT KNOBS deploy.sh, их пробрасывает
  redeploy.sh), `OOMPolicy=continue`, `BindsTo=` юнита деплоя, с `oom_score_adj=1000`.
  - При превышении ядро убивает только pytest в его cgroup; бот и xray не страдают, deploy.sh
    жив, flaky-повтора нет. Причина — `tests_oom`; в боте: «Тесты: превышен лимит памяти на тесте
    N из M: <nodeid последнего начатого теста>», лимит и пик (`memory.peak`); Phase 1 остановлен,
    ничего не изменено.
  - Нет systemd-run / cgroup v2 / memory controller / учёта swap — тесты идут без лимита (но с
    `oom_score_adj=1000`), деплой не падает, бот показывает предупреждение `tests_unlimited`.
  - Если systemd всё же убил сам юнит деплоя и строки итога нет, бот пишет «деплой убит
    нехваткой памяти (OOM)», а не «шаг неизвестен» (`oom_killed`).
  - CI-бюджет (550) ниже потолка (640M + 512M swap), поэтому рост памяти ловится в CI раньше,
    чем на деплое.
