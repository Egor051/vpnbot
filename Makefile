.PHONY: lint lint-venv compile typecheck typecheck-scripts shellcheck test test-rss audit audit-dev check update-hashes upgrade-deps sync-constraints

# Mirror the checks run in CI (.github/workflows/ci.yml) so `make check` locally
# matches what the pipeline enforces.
MYPY_PATHS = bot/ services/ adapters/ config/ models/ utils/ repositories/ db/ hy2_auth/ subscription_server/ warp/ main.py init_db.py deploy/service-env.py deploy/drift-report.py deploy/ci-verdict.py deploy/phase1-smoke.py deploy/db-migration-check.py scripts/release.py scripts/ci_plan.py scripts/service_phrases.py

# The root helpers written in Python have no .py extension, so neither `ruff
# check .` nor MYPY_PATHS reached them. The one list of them is
# [tool.ruff] extend-include in pyproject.toml (ruff reads it itself); mypy gets
# the same list from here.
PY_SCRIPTS = $(shell python -c 'import tomllib; print(" ".join(tomllib.load(open("pyproject.toml", "rb"))["tool"]["ruff"]["extend-include"]))')

# Every tracked bash script: *.sh plus the extensionless helpers whose shebang
# names bash/sh. Found by shebang, so a new helper is checked without a list edit.
# The case patterns are written `(pat)` so make's $(shell) sees balanced parentheses.
SH_SCRIPTS = $(shell for f in $$(git ls-files -- scripts deploy tests/e2e); do case "$$f" in (*.sh) echo "$$f" ;; (*.*) ;; (*) head -n 1 "$$f" | grep -qE '^\#!.*(/|env )(ba)?sh( |$$)' && echo "$$f" ;; esac; done)

# Linting runs out of a dedicated tooling venv, never out of the ambient
# interpreter and never out of the production venv. `python -m ruff` lints with
# whichever ruff the caller's PATH happens to resolve, and on the deploy host
# that is /opt/vpn-service/.venv, which carries an orphaned ruff that stopped
# tracking this pin — so the same tree could pass locally and fail in CI purely
# on tool version. Reaching for `--isolated` to sidestep it makes that worse: it
# drops pyproject.toml, and with it `preview = true`, so the preview-only RUF
# rules silently stop running.
#
# RUFF_PIN is READ from the dev pin file below, never restated here. There is
# exactly one place to change the ruff version — requirements-dev.txt — and this
# target, CI and the hashed constraints all follow it. The wheel itself is
# installed with --require-hashes from ruff's entry in constraints-dev-hashed.txt,
# like every other package CI installs (tests/test_repo_metafiles.py keeps the
# two pins equal).
LINT_VENV        = .venv-lint
LINT_RUFF        = $(LINT_VENV)/bin/ruff
LINT_PIN_FILE    = requirements-dev.txt
LINT_HASHED_FILE = constraints-dev-hashed.txt
RUFF_PIN         = $(shell sed -n 's/^ruff==\([^[:space:]#]*\).*/\1/p' $(LINT_PIN_FILE))

# Rebuild only when the venv is missing or its ruff does not match the pin, so a
# repeat `make lint` costs one `ruff --version` call and no network. The rebuild
# deletes LINT_VENV first: it must therefore be a path inside the checkout (no
# absolute path, no `..`) and, when it exists, a venv (pyvenv.cfg) — so that
# `make lint LINT_VENV=bot` cannot delete bot/.
lint-venv:
	@case "$(LINT_VENV)" in ("" | . | /* | *..*) echo "make: LINT_VENV must be a relative path inside the checkout, got '$(LINT_VENV)'" >&2; exit 1 ;; esac
	@test -n "$(RUFF_PIN)" || { echo "make: no 'ruff==' pin found in $(LINT_PIN_FILE)" >&2; exit 1; }
	@if [ "$$($(LINT_RUFF) --version 2>/dev/null)" != "ruff $(RUFF_PIN)" ]; then \
	  if [ -e "$(LINT_VENV)" ] && [ ! -f "$(LINT_VENV)/pyvenv.cfg" ]; then \
	    echo "make: $(LINT_VENV) exists and is not a venv (no pyvenv.cfg) — refusing to delete it" >&2; exit 1; \
	  fi; \
	  grep -q '^ruff==$(RUFF_PIN) ' $(LINT_HASHED_FILE) || { echo "make: $(LINT_HASHED_FILE) does not pin ruff==$(RUFF_PIN) — run make update-hashes" >&2; exit 1; }; \
	  echo "bootstrapping $(LINT_VENV) with ruff==$(RUFF_PIN) (pinned in $(LINT_PIN_FILE), hashes from $(LINT_HASHED_FILE))"; \
	  rm -rf "$(LINT_VENV)"; \
	  python3 -m venv "$(LINT_VENV)" || exit 1; \
	  awk '/^ruff==/ { p = 1; print; next } p && /^ +--hash=/ { print; next } p { exit }' $(LINT_HASHED_FILE) > "$(LINT_VENV)/ruff-hashed.txt"; \
	  "$(LINT_VENV)/bin/pip" install -q --disable-pip-version-check --require-hashes --no-deps -r "$(LINT_VENV)/ruff-hashed.txt" || exit 1; \
	fi

lint: lint-venv
	$(LINT_RUFF) check .

compile:
	python -m compileall .

typecheck:
	python -m mypy --strict $(MYPY_PATHS)

# --scripts-are-modules: each helper is its own module (named after its file), so
# one mypy run checks them all instead of tripping over 32 "__main__" modules.
# --no-warn-unused-configs: the [[tool.mypy.overrides]] for aiogram & co. are
# unused here by design (the helpers are stdlib-only), not a config mistake.
typecheck-scripts:
	@test -n "$(PY_SCRIPTS)" || { echo "make: no helpers in [tool.ruff] extend-include of pyproject.toml" >&2; exit 1; }
	python -m mypy --strict --scripts-are-modules --no-warn-unused-configs $(PY_SCRIPTS)

# Severity warning and up. SC2317 ("unreachable") is excluded: it fires on every
# function that only a trap or an indirect call runs, which is how the deploy and
# installer scripts are built.
shellcheck:
	@command -v shellcheck >/dev/null 2>&1 || { echo "make: shellcheck not found (apt-get install shellcheck, or pip install shellcheck-py into a venv of your own)" >&2; exit 1; }
	@test -n "$(SH_SCRIPTS)" || { echo "make: no bash scripts found (is this a git checkout?)" >&2; exit 1; }
	shellcheck -x -S warning -e SC2317 $(SH_SCRIPTS)

# Per-layer coverage floors: the same numbers CI enforces in the "Coverage floor"
# steps of .github/workflows/ci.yml. Raise them there and here together.
FLOOR_REPOSITORIES = 88
FLOOR_WARP         = 89
FLOOR_SERVICES     = 83
FLOOR_ADAPTERS     = 76

# As in CI's job `tests`: four worker processes (pytest-xdist). On a machine with less than
# ~2 GB free: `make test PYTEST_WORKERS=` — one process, the same result, slower.
PYTEST_WORKERS = -n 4 --dist worksteal

test:
	python -m pytest --cov=. --cov-report=term-missing --cov-fail-under=71 -rs $(PYTEST_WORKERS)
	python -m coverage report --include='repositories/*' --fail-under=$(FLOOR_REPOSITORIES) > /dev/null
	python -m coverage report --include='warp/*' --fail-under=$(FLOOR_WARP) > /dev/null
	python -m coverage report --include='services/*' --fail-under=$(FLOOR_SERVICES) > /dev/null
	python -m coverage report --include='adapters/*' --fail-under=$(FLOOR_ADAPTERS) > /dev/null

# Peak RSS budget (MB = kbytes / 1024, as the gate prints it) of deploy.sh Phase 1's pytest — the ONE place it lives
# (CLAUDE.md «Бюджет и проверка»). Phase 1 runs the WHOLE suite in one process, as
# root, on a 1 vCPU / ~1 GB host next to the live production services; CI's
# phase1-rss job runs `make test-rss`, and so does anyone measuring locally.
# Measured: 432 MB peak on f276748, 451 MB on 777d07e (7203 passed); the budget is that plus headroom.
# Raise it only for growth that is justified, with the peak BEFORE and AFTER in the
# PR. The command after `--` is deploy.sh Phase 1's, verbatim (no xdist, no path).
PYTEST_RSS_BUDGET_MB = 550

test-rss:
	python scripts/pytest_rss_gate.py --budget-mb $(PYTEST_RSS_BUDGET_MB) -- python -m pytest -q -p no:cacheprovider

audit:
	python -m pip_audit -r requirements.txt -r constraints.txt

# The dev/test set: pytest, mypy, ruff, pip-audit, pip-tools and everything they
# pull in. Not imported by the bot, but CI installs it and deploy.sh Phase 1
# installs it as root on the production host (its test venv) — so it is audited
# the same way, with no --ignore-vuln exceptions. --disable-pip: the file is fully
# hashed, so nothing is resolved, the pinned set is what is checked.
audit-dev:
	python -m pip_audit --disable-pip -r constraints-dev-hashed.txt

check: lint compile typecheck typecheck-scripts shellcheck test audit audit-dev

# Stamped into the header of both hashed files in place of the raw pip-compile
# invocation, so the header names the command a human should actually re-run and
# does not churn depending on which target regenerated it.
export CUSTOM_COMPILE_COMMAND = make update-hashes

# Re-pin the transitive tree for the versions currently in requirements*.txt.
# Direct deps keep their pins; anything already pinned in the output files is
# also kept, so this does NOT pick up new upstream releases — use `upgrade-deps`
# for that, or name the packages to move (a transitive one with an advisory, say):
#
#   make update-hashes UPGRADE_PACKAGES="urllib3 filelock"
#
# Run it under Python 3.12 from a venv installed from constraints-dev-hashed.txt:
# that set pins a pip-compile and a pip that work together (pip-tools 7.7.0 needs
# pip >= 26.2.2; 7.6.0 crashed under pip 26 with a TypeError in
# make_requirement_preparer). Only these targets run pip-compile — CI installs
# from the hashed files.
UPGRADE_PACKAGES ?=
UPGRADE_FLAGS     = $(addprefix --upgrade-package ,$(UPGRADE_PACKAGES))

update-hashes:
	pip-compile --generate-hashes $(UPGRADE_FLAGS) --output-file constraints-hashed.txt requirements.txt
	pip-compile --generate-hashes --allow-unsafe $(UPGRADE_FLAGS) --output-file constraints-dev-hashed.txt requirements.txt requirements-dev.txt
	# Keep the un-hashed audit set (constraints.txt) byte-for-byte version-aligned
	# with constraints-hashed.txt so pip-audit checks exactly what gets installed.
	$(MAKE) sync-constraints

# Same as `update-hashes`, but lets every transitive dependency float up to its
# newest compatible release instead of holding the existing pins. Bump the direct
# pins in requirements*.txt first, then run this — otherwise the direct deps stay
# put while their dependencies move, which is rarely what a dependency bump means.
upgrade-deps:
	pip-compile --upgrade --generate-hashes --output-file constraints-hashed.txt requirements.txt
	pip-compile --upgrade --generate-hashes --allow-unsafe --output-file constraints-dev-hashed.txt requirements.txt requirements-dev.txt
	$(MAKE) sync-constraints

# Derive constraints.txt (used by pip-audit) from the pinned, hashed set so the
# two can never drift. Run on its own after a manual hashed-file edit, or via
# `update-hashes`.
sync-constraints:
	python scripts/sync-constraints.py
