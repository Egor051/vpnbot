# Contributing

**Read [CLAUDE.md](CLAUDE.md) first.** The production hosts are 1 vCPU / ~1 GB RAM.
`scripts/deploy.sh` takes CI's verdict for the commit; without one it runs this whole test suite on
them, in one process, next to the live services: CLAUDE.md has the memory rules for runtime code and tests, the peak-RSS budget and
`make test-rss`, the command that checks it (CI runs it before every release).

## Development Environment

### Prerequisites

- Python 3.12 (3.12.x)
- Linux (Ubuntu recommended; privileged deploy flows require Linux system tools)
- git

### Clone and install

```bash
git clone https://github.com/Egor051/vpnbot.git
cd vpnbot
python3.12 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r constraints-hashed.txt
pip install --require-hashes -r constraints-dev-hashed.txt
```

Both files are hash-pinned, the same sets CI and the deploy hosts install: the first is the
runtime set, the second the dev/test set (the runtime packages at their production versions
plus pytest, mypy, ruff, pip-audit and pip-tools). Do not `pip install --upgrade pip`: pip is
pinned in the dev set too.

### Environment file

Copy `.env.example` to `.env` and fill in the required values. Only `BOT_TOKEN` is required
for startup; `ADMIN_IDS` may stay empty, and the first superadmin then claims the bot with the
installer's one-time link ([docs/install.md](docs/install.md)) — for a local run, put your own
Telegram ID in it. VPN backend values (`XRAY_*`, `AWG_*`, etc.) are only needed when
testing that specific key type. Never commit your `.env`.

```bash
cp .env.example .env
# edit .env with your values
```

For local development without a privileged VDS, set `PRIVILEGE_HELPERS_ENABLED=false`. The
bot will call config adapters directly without going through sudo helpers.

## Code Quality

All gates below match what CI runs. Pass them locally before pushing.

### Lint (CI gate)

CI runs the full ruff check (style, security, and bugbear rules) through the
Makefile, and so should you:

```bash
make lint
```

`make lint` builds a dedicated `.venv-lint/` from the `ruff==` pin in
`requirements-dev.txt` and runs ruff out of it. Use it instead of a bare
`python -m ruff` — that lints with whatever ruff your PATH resolves (on the
deploy host, an orphaned copy in `/opt/vpn-service/.venv`), which checks the same
tree against different rules than CI does. The venv is rebuilt only when its ruff
does not match the pin, so repeat runs cost nothing.

For the same reason, do not reach for `ruff --isolated` to dodge a version
mismatch: it ignores `pyproject.toml`, which drops `preview = true` and silently
disables the preview-only `RUF` rules that CI still enforces.

For a fast pre-commit subset of the most critical rules:

```bash
make lint-venv && .venv-lint/bin/ruff check . --select=E9,F63,F7,F82
```

### Format

Ruff's formatter is not a CI gate, but run it from the same pinned venv:

```bash
make lint-venv
.venv-lint/bin/ruff format --check .   # check only
.venv-lint/bin/ruff format .           # apply
```

### Compile check

```bash
python -m compileall .
```

### Type checking

CI runs strict mypy over the source packages plus the entry points, and over the root
helpers written in Python without a `.py` extension:

```bash
make typecheck             # mypy --strict $(MYPY_PATHS): the Makefile holds the one list
make typecheck-scripts     # the helpers listed in [tool.ruff] extend-include of pyproject.toml
```

All modules under those packages require full type annotations
(`strict = true` in `pyproject.toml`). A new package goes into `MYPY_PATHS`; a new
extensionless Python helper goes into `extend-include` (`tests/test_repo_metafiles.py`
fails until it is there), which also makes `ruff check .` lint it.

### Shell scripts

```bash
make shellcheck
```

Runs `shellcheck -x -S warning` over every tracked bash script under `scripts/`, `deploy/`
and `tests/e2e/` (it needs `shellcheck` on PATH). Silence a finding only with a
`# shellcheck disable=SCxxxx  # why` directive on the line above it.

### Dependency audit

```bash
make audit
```

This runs `pip_audit` over `requirements.txt` + `constraints.txt` with no
ignored advisories (`make audit` carries no `--ignore-vuln` exceptions). Run it
before adding or upgrading a dependency; a clean run must report no known
vulnerabilities. `make audit-dev` does the same for the dev/test set
(`constraints-dev-hashed.txt`), which the deploy host installs for Phase 1 and runs as
root.

## Running Tests

```bash
python -m pytest
```

With coverage report:

```bash
python -m pytest --cov=. --cov-report=term-missing
```

CI enforces a minimum of 71% branch coverage overall, plus a per-layer floor for
`repositories/`, `warp/`, `services/` and `adapters/` (the `coverage report
--include=... --fail-under=N` steps in `.github/workflows/ci.yml`). The floors are a
ratchet: when a PR raises a layer's coverage, raise its floor to the new CI value
minus one. Tests live in `tests/` and do not require a live VPN server — all
system-level calls are mocked.

`make test` is the same run as CI's: coverage on four worker processes (pytest-xdist, `-n 4
--dist worksteal`). `make test PYTEST_WORKERS=` runs it in one process. deploy.sh Phase 1 never
uses workers, so a test must pass both ways.

**Peak memory.** The `phase1-rss` CI job runs the suite as deploy.sh Phase 1 does, in one process,
under a peak-RSS budget (`PYTEST_RSS_BUDGET_MB` in the Makefile, the one place it lives):

```bash
make test-rss
```

It prints the peak and the budget and fails over it. In CI it is not on every PR (see
[What CI Runs](#what-ci-runs)), so run it yourself after adding heavy tests or fixtures. A PR that noticeably changes memory
quotes the peak before and after (CLAUDE.md «Бюджет и проверка»).

When adding a feature, add or update tests in `tests/`. Name files after the
feature area, e.g. `test_<area>.py`.

**No network from a test.** Without a verdict of CI `scripts/deploy.sh` runs this suite on the production
host, so a test must never reach a real address and never depend on what happens
to listen on `127.0.0.1` there. The autouse guard in `tests/conftest.py` records
every connection or datagram to a non-loopback address and every DNS lookup but
`localhost`, refuses it, and fails the test on teardown. Stub the probe or client
instead (e.g. both `relay_health.tls_probe` and `relay_health.udp_relay_probe`
when a test builds the relay health monitor), and use the reserved names in test
data — `*.example.net` (RFC 2606) and the TEST-NET ranges `192.0.2.0/24`,
`198.51.100.0/24`, `203.0.113.0/24` — never a real host of the project. CI holds the
production host's ports on loopback (`tests/e2e/host_like_env.sh`,
`tests/host_like_ports.py`) so a test that relies on a free port fails there.

## All Local Gates at Once

```bash
make check
make test-rss
```

`make check` runs `lint`, `compile`, `typecheck`, `typecheck-scripts`, `shellcheck`, `test`
(pytest with ≥ 71% coverage, then the per-layer floors) and `audit` and `audit-dev`, in that
order; `make test-rss` is the peak-memory gate of the `phase1-rss` job.

## What CI Runs

`.github/workflows/ci.yml`:

- **A pull request** runs the whole suite once, in the job `tests`: the static checks, then pytest
  with coverage on four workers, with the deploy host's interfaces and ports, from a detached
  worktree. The end-to-end jobs run next to it on machines of their own.
- **`phase1-rss` and `phase1-oom-e2e`** (the memory of Phase 1's pytest, a second full run) come
  with a pull request from `release/*`, a run by hand (Actions → CI → Run workflow), a change of
  `tests/conftest.py`, `scripts/deploy.sh`, `scripts/pytest_rss_gate.py` or a constraints file, and
  any commit whose version has no tag yet. No release goes out without them.
- **A push to main** skips every heavy job when the pull request's run has passed on the very same
  tree: the first job, `already-tested`, compares the trees (`scripts/ci_plan.py`) and says in its log
  what it decided and why. Another tree, a squash merge, no answer from GitHub or any other doubt is a
  full run. **The servers rely on this run**: a deploy of the commit asks for it instead of repeating the
  suite ([docs/deployment.md](docs/deployment.md#cis-verdict-instead-of-the-suite)). While it runs a deploy
  stops, when it is red too. `deploy/ci-verdict.py` knows the workflow's file and three of its jobs by name
  (`Dependency Audit`, `Is this tree already tested?`, `Tests Python …`); `tests/test_ci_verdict.py` fails
  when one is renamed.
- **`dependency-audit`** runs always and nothing waits for it. A new advisory makes that job, and with it
  the run, red while the tests still show their own result; a deploy goes on with a warning. A release needs a green run on main
  (`scripts/release.py`), so it waits until the advisory is dealt with.

## Code Standards

- Target Python 3.12 (3.12.x); use modern type-hint syntax (`X | Y`, `list[X]`, etc.).
- All public functions in the source packages require type annotations.
- Use `async def` for I/O-bound operations.
- Use per-user async locks (`services/user_locks.py`) when mutating user-owned state.
- Use config file locks (`adapters/file_lock.py`) when writing VPN config files.
- Use `adapters/shell_runner.py` instead of raw `subprocess` for shell commands.
- Mask secrets in logs and audit records via `utils/redact.py` and `services/audit.py`.
- Read all paths and settings from `config/settings.py`; do not hardcode paths.
- Keep backend adapters free of Telegram/bot logic; keep bot handlers free of
  infrastructure calls.
- A helper, the relay agent or a deploy script answers with a code and its parameters, not only with
  a phrase (see below).

### Texts from Outside the Catalogues

The interface has two languages; the root helpers, the relay agent and `deploy.sh` have one, English, and it
is for the log. A phrase of theirs never goes into a message as it is:

1. **The helper sends a code and parameters next to the English text**: `phrase("<code>", "English {x}", x=…)`
   from `scripts/wizard/vpn-bot-wizard-lib` (the relay agent and the package helpers carry the same block), so
   the answer has `msg` and `args` beside `message`, `<key>_msg` / `<key>_args` beside any other key. The text
   stays: older bots and the log read it. A helper that only prints lines is recognised by their text.
2. **The bot says it through `services/service_text.py`**: `say()` for a text, `say_code()` for a state, a step or
   a verdict, `service_error_text()` for an exception. A code the bot does not know becomes a general phrase, and
   the source text goes to the collapsed «Технические подробности», so the cause is never lost. The output of
   other programs (apt, git, nginx, Xray, Cloudflare) is not translated: say the cause and what to do first, and
   give the output to the details.
3. **A new phrase or code** goes into `i18n/service_en.py` (the helper's own template) and `i18n/service_ru.py`;
   `python scripts/service_phrases.py --write` renews `docs/service-phrases.tsv`. The Russian text says what happened, what it
   means and what to press; it is not a word-for-word translation.
4. **A service error** is raised with `key=` (and `params=`) of a string in `i18n/ru.py` and `i18n/en.py`; its own text is
   for the log.
5. **An English term that stays English in Russian** (a protocol, a program, a file, a variable) is listed in
   `i18n/keep_english.txt`. In doubt, keep the English term.

`tests/test_service_codes.py` holds every code of the sources against both catalogues, `tests/test_russian_*.py`
render the screens with typical answers, `tests/test_no_raw_answers.py` refuses a raw `message`, `error` or `why` in a
message and a Russian literal in the code.

### Texts of the Owner

What the owner of the bot says to the users — a rule, an advice, a contact, a promise, a notification — is not a string
of the catalogues but a slot of `SLOTS` in `services/user_texts.py`, shown by `user_text()` alone
([docs/user-texts.md](docs/user-texts.md)). The catalogues keep its placeholder: a short neutral phrase without rules,
contacts, promises, opinions and names of apps. A neutral technical text (a status, an error, the question of a step)
stays a plain string.

A new slot of a bot that is already running needs its words in the database as well: when the text replaces a string the
users read today, the migration of that version writes that string, as `_migrate_v58` does. `tests/test_user_texts_guard.py`
refuses a slot shown through `t()` and a placeholder that says too much.

### No Console

The owner runs the bot, main and the relays from Telegram. A text of the catalogues does not ask to do anything on
a server: no command to run, no .env to edit, no bot to restart, no journal to read. `tests/test_no_console.py`
reads all four catalogues, in both languages, and fails on such a text.

1. **Name the button**: «Нажмите «🩹 Доделать»», and put that button under the message.
2. **No button, but the bot can do it** — make the step a wizard mode or a helper's command, then see 1.
3. **It cannot be a button** (no agent on the relay, a secret, the check that you can still log in): a line
   `key | reason` in the section `[постоянные]` of `i18n/console_allowed.txt`.

There is no list of «a later pull request will do it»: the button comes with the text, or in a pull request before it.
What stays in the console for good, and why: [docs/zero-cli.md](docs/zero-cli.md).

What the bot itself does is not a request: «Бот проверит sshd -t» and «apt-get upgrade failed» pass. If the test cannot
tell a step's name from a command, that is a permanent exception with the reason. A line whose key is gone or whose text
no longer asks for anything fails the test too: delete it.

## Commit Message Format

Use [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<scope>): <subject>
```

Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`, `security`

Examples:

```
feat(xray): add short-ID rotation on key create
fix(awg): handle missing interface during reconciliation
docs: update deployment guide for managed MTProto
test(socks5): add helper revoke regression tests
perf: parallelize traffic-stats refresh
security: mask AWG preshared key in audit output
```

Scope is optional but encouraged for non-trivial changes. Keep the subject
concise and in the imperative mood ("add", not "added" or "adds").

## Branch Naming

```
<type>/<short-description>
```

Examples:

```
feat/mtproto-per-user-revoke
fix/xray-startup-reconcile
docs/contributing-guide
test/audit-privacy-coverage
```

## Testing Network Components Locally

The test suite mocks all system-level calls. For end-to-end testing against a
real VPN backend:

1. Set up a staging Ubuntu VM or VDS (do not use production).
2. Install Xray and/or AmneziaWG on the VM.
3. Set `PRIVILEGE_HELPERS_ENABLED=false` for dev (direct adapter calls, no sudo helpers).
4. Run `python init_db.py` to initialise the database.
5. Run `python main.py` and interact via Telegram.
6. Check logs with `journalctl -u vpn-bot` or the configured `LOG_DIR`.

For SOCKS5 or managed MTProto testing, install Dante/MTProxy on the staging server
and set `PRIVILEGE_HELPERS_ENABLED=true` with the helpers deployed as described in
`docs/deployment.md` and `deploy/helpers/README.md`.

## Security Considerations

When adding features, observe these requirements:

- **Secret masking**: Any new credential or token must be redacted in logs and
  audit records. Add patterns to `utils/redact.py` and cover them with tests.
- **Privilege separation**: Root-only operations (config writes, service restarts,
  user management) must go through the sudo helpers in `deploy/helpers/`. Never
  call elevated commands directly from bot or service code.
- **Ownership checks**: Users must see only their own VPN keys and proxy accesses.
  Admin-only actions must validate the caller's role (`bot/guards.py`).
- **Input validation**: Validate any input that reaches the database, config files,
  or shell commands. Do not build shell command strings from user-supplied data.
- **Config atomicity**: Xray and AWG config writes must use the backup/rollback
  pattern in `adapters/xray_config.py` and `adapters/awg_config.py`.
- **New environment variables**: Add to `.env.example` (empty value) and
  `config/settings.py`, and document the variable (valid range, security impact)
  in `docs/configuration.md` — the canonical reference the drift-guard test checks — and
  in its mirror `docs/configuration.ru.md`.
- **Documentation**: User-facing docs live in `docs/` as bilingual pairs
  (`<name>.md` + `<name>.ru.md`). When you change one language, mirror the change in
  the other; `README.md` and `README_RU.md` stay short and link into `docs/`.
- **New dependencies**: Add the pin to `requirements.txt` (or
  `requirements-dev.txt`), run `make update-hashes` (under Python 3.12) to
  regenerate the constraints files, and run `make audit` and `make audit-dev` before
  committing. Never
  hand-edit `constraints.txt` — it is generated from `constraints-hashed.txt`.

## Pull Request Process

1. Open a PR against `main` with a descriptive title following the commit format.
2. Fill in the PR template: summary, change type, affected areas, testing steps,
   and security checklist.
3. All CI gates must pass (ruff, compileall, mypy over the packages and the helpers,
   shellcheck, pytest ≥ 71% coverage plus per-layer floors, the peak-RSS budget, pip_audit
   over both dependency sets).
4. A reviewer will check security implications, code clarity, test coverage, and
   adherence to project conventions.
5. Address review comments.
6. PRs are merged with a merge commit: that is how CI on main recognises a tree it has tested.
   A squash merge is tested again in full. A release PR becomes a release by itself:
   [docs/releasing.md](docs/releasing.md).

Do not force-push to `main`. Keep feature branches focused on a single change.
