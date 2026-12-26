#!/usr/bin/env bash
#
# redeploy.sh — the single entry point for production redeploys of the VPN bot.
#
# It is a thin, self-contained wrapper around scripts/deploy.sh. It performs NO
# production mutation itself: it fetches origin/main, re-executes itself as
# origin/main's copy of this file when the checkout's copy differs, pulls
# deploy.sh straight FROM tip-of-main (never the working tree), and launches it
# detached under systemd so an SSH disconnect can never strand a half-finished
# deploy. deploy.sh does all the real work — including refreshing the out-of-repo
# /usr/local/sbin helpers (install_out_of_repo_helpers) — so this wrapper
# deliberately does NOT touch helpers.
#
# Usage (always as root):
#   sudo bash scripts/redeploy.sh           # normal deploy of origin/main
#   sudo CHECK=1 bash scripts/redeploy.sh   # inspection only: Phase 1, no mutations (PHASE1_ONLY=1)
#   sudo FORCE=1 bash scripts/redeploy.sh   # redeploy even when HEAD already == origin/main
#   sudo ALLOW_BACKEND_CONFIG_DRIFT=1 bash scripts/redeploy.sh   # forward a deploy.sh knob
#   sudo REDEPLOY_ATTACH=pipe bash scripts/redeploy.sh   # no terminal: wait, exit with deploy.sh's code
#   sudo DEPLOY_REF=main bash scripts/redeploy.sh   # a relay: follow main instead of the newest release
#   sudo FORCE_TESTS=1 bash scripts/redeploy.sh     # run the tests even when a CHECK=1 run just passed them
#   sudo ROLLBACK_ARCHIVE=backup-<tag>-<ts>.tar.gz bash scripts/redeploy.sh   # back to the revision of a deploy backup
#                                                    (no fetch: HEAD's deploy.sh runs; CHECK=1 prints the plan)
#
# deploy.sh's gate bypasses (ALLOW_*) and tuning timeouts go on the same command
# line, AFTER `sudo` (sudo drops the caller's environment). Only the names in
# DEPLOY_ENV_PASSTHROUGH below are forwarded; an ALLOW_* that is not on that list
# stops the wrapper before it does anything.
#
# The same commands deploy an L4 relay host: deploy.sh reads NODE_ROLE from the
# host's .env (main | relay) and runs the matching flow, so this wrapper has no
# role of its own (docs/relay.md, "A new relay from scratch"). A relay deploys the
# newest release tag, or DEPLOY_REF=<tag|main|sha>, and its deploy.sh hands over to
# that revision's own deploy.sh — the wrapper still only fetches origin/main and
# starts origin/main's copy. The relay agent's `update` runs this wrapper too.
#
# CHECK and FORCE are independent. CHECK maps to deploy.sh's PHASE1_ONLY=1 and is
# the recommended first step on any host you have not just deployed. Recommended
# flow: `sudo CHECK=1 bash scripts/redeploy.sh` (read the report), then
# `sudo bash scripts/redeploy.sh`.

set -euo pipefail

# --------------------------------------------------------------------------- #
# Tunables — overridable, with defaults that match scripts/deploy.sh.
# --------------------------------------------------------------------------- #
APP_DIR="${APP_DIR:-/opt/vpn-service}"          # production checkout
DEPLOY_UNIT="${DEPLOY_UNIT:-vpn-bot-deploy}"    # transient systemd unit name for the run
# Where tip-of-main deploy.sh is written: a root-only directory (never world-writable
# /tmp — a local user could pre-create a fixed name there and keep write access to a
# script root then runs), replaced atomically (write_deploy_sh).
TMP_DEPLOY="${TMP_DEPLOY:-/run/vpn-bot-redeploy/deploy.sh}"
LOG_DIR="${REDEPLOY_LOG_DIR:-/root}"            # where the tee'd run log is kept
CHECK="${CHECK:-0}"                             # 1 => inspection only  (=> PHASE1_ONLY=1)
FORCE="${FORCE:-0}"                             # 1 => redeploy even if already up to date
# How the detached run is attached to THIS process: `pty` (default) streams it to the
# operator's terminal; `pipe` is for a caller without a terminal — the setup wizard
# (scripts/wizard/vpn-bot-wizard-update, docs/wizard.md): `systemd-run --wait --pipe`
# under `set -o pipefail`, so this wrapper waits for deploy.sh and exits with ITS code
# (with --pty the pipeline's code is tee's). Anything else is refused before any work.
REDEPLOY_ATTACH="${REDEPLOY_ATTACH:-pty}"

# --------------------------------------------------------------------------- #
# deploy.sh knobs forwarded to the detached run — an explicit allowlist.
# --------------------------------------------------------------------------- #
# systemd-run starts deploy.sh in a fresh environment: nothing set on THIS command
# line reaches it unless it is put on the `env` line in launch_deploy. Each name
# below is forwarded when it is set to a non-empty value, verbatim; nothing else
# is, and the environment is never forwarded wholesale.
#   * Every ALLOW_* gate bypass deploy.sh reads.
#     tests/test_redeploy_env_passthrough.py compares this list with the ALLOW_*
#     names in deploy.sh and fails when deploy.sh gains one that is missing here.
#   * The tuning timeouts an operator actually sets.
#   * DEPLOY_REF: which revision a relay deploys (deploy.sh refuses it on the main
#     server unless it is `main`).
#   * FORCE_TESTS / PHASE1_STAMP_TTL: the Phase 1 stamp (deploy.sh, «The Phase 1
#     stamp»): FORCE_TESTS=1 runs the tests although a `CHECK=1` run just passed them.
#   * ROLLBACK_ARCHIVE: the version rollback of the main server (docs/version-rollback.md),
#     DEPLOY_ROLLBACK: a relay's way back to an older release (DEPLOY_REF=<tag>).
#   * PHASE1_TEST_MEMORY_MAX / PHASE1_TEST_SWAP_MAX: the memory limit of Phase 1's
#     pytest (deploy.sh, «Phase 1's pytest in a cgroup of its own»).
# An ALLOW_* that is set but NOT listed (a typo, or a new deploy.sh flag nobody
# added here) used to be dropped silently, and deploy.sh then stopped on the very
# gate it was meant to open. check_allow_env refuses to run instead.
DEPLOY_ENV_PASSTHROUGH=(
  ALLOW_MODEL_SWITCH
  ALLOW_UNIT_DRIFT
  ALLOW_BACKEND_CONFIG_DRIFT
  ALLOW_SCHEMA_DOWNGRADE
  ALLOW_SSH_CHANGE
  SCHEMA_WAIT_TIMEOUT
  HY2_AUTH_BIND_TIMEOUT
  DEPLOY_REF
  DRIFT_ACCEPTED
  FORCE_TESTS
  PHASE1_REUSE_STAMP
  PHASE1_STAMP_TTL
  PHASE1_TEST_MEMORY_MAX
  PHASE1_TEST_SWAP_MAX
  ROLLBACK_ARCHIVE
  DEPLOY_ROLLBACK
)
deploy_env=()

# Refuse an ALLOW_* variable this wrapper would not forward. Any value counts —
# empty and 0 included — because the name itself is the mistake.
check_allow_env() {
  local name known
  local -a unknown=()
  for name in ${!ALLOW_@}; do
    for known in "${DEPLOY_ENV_PASSTHROUGH[@]}"; do
      [[ "$name" == "$known" ]] && continue 2
    done
    unknown+=("$name")
  done
  (( ${#unknown[@]} == 0 )) && return 0
  {
    echo "redeploy: refusing to run — unknown ALLOW_* variable(s): ${unknown[*]}"
    echo "redeploy:   deploy.sh runs under systemd-run and never sees this shell's environment, so the gate it was meant to open would stay shut."
    echo "redeploy:   names this wrapper forwards: ${DEPLOY_ENV_PASSTHROUGH[*]}"
    echo "redeploy:   fix the spelling, or add the new deploy.sh flag to DEPLOY_ENV_PASSTHROUGH in scripts/redeploy.sh"
  } >&2
  return 1
}

# deploy.sh's read-only modes are NOT this wrapper's knobs: set on its command line
# they used to be dropped without a word (systemd-run starts deploy.sh in a fresh
# environment), so `PHASE1_ONLY=1 bash scripts/redeploy.sh`, meant as a look, ran a
# full production deploy. Refused before anything else, with the right command.
check_mode_env() {
  if [[ -n "${PHASE1_ONLY:-}" && "${PHASE1_ONLY}" != "0" ]]; then
    echo "redeploy: refusing to run — PHASE1_ONLY is deploy.sh's knob and is not forwarded; this wrapper's read-only Phase 1 is CHECK=1 (sudo CHECK=1 bash scripts/redeploy.sh)" >&2
    return 1
  fi
  if [[ -n "${ROLLBACK_LIST:-}" && "${ROLLBACK_LIST}" != "0" ]]; then
    echo "redeploy: refusing to run — ROLLBACK_LIST is read by deploy.sh itself and is not forwarded; list the backups with: sudo ROLLBACK_LIST=1 bash scripts/deploy.sh" >&2
    return 1
  fi
  return 0
}

# A second redeploy.sh while a deploy runs would replace the deploy.sh the running
# bash is reading (bash reads a script as it goes), and only then would systemd-run
# refuse the duplicate unit. So: nothing is written or launched while the deploy
# unit is active (or starting/stopping).
check_no_deploy_running() {
  local state
  state="$(systemctl is-active "$DEPLOY_UNIT" 2>/dev/null || true)"
  case "$state" in
    active|activating|deactivating|reloading|refreshing)
      echo "redeploy: refusing to run — ${DEPLOY_UNIT} is ${state}: a deploy is already running (journalctl -u ${DEPLOY_UNIT} -n 50); nothing was changed" >&2
      return 1 ;;
  esac
  return 0
}

# Write deploy.sh of <rev> to TMP_DEPLOY: into a new file next to it, then rename it
# over TMP_DEPLOY, so whoever still reads the old file keeps its own inode. The
# directory is created root-only when missing.
write_deploy_sh() {
  local rev="$1" dir tmp
  dir="$(dirname -- "$TMP_DEPLOY")"
  [[ -d "$dir" ]] || install -d -m 0700 -- "$dir"
  tmp="$(mktemp "${TMP_DEPLOY}.XXXXXXXX")"
  if ! git show "${rev}:scripts/deploy.sh" > "$tmp"; then
    rm -f -- "$tmp"
    return 1
  fi
  chmod 0600 -- "$tmp"
  mv -f -- "$tmp" "$TMP_DEPLOY"
}

# Translate this wrapper's CHECK/FORCE into deploy.sh's own env knobs, then add
# every DEPLOY_ENV_PASSTHROUGH name that is set and non-empty, as NAME=value words
# for `env`. CHECK=1 => PHASE1_ONLY=1 (read-only Phase 1); FORCE is passed
# through as-is.
build_deploy_env() {
  local name
  deploy_env=()
  [[ "$CHECK" == "1" ]] && deploy_env+=("PHASE1_ONLY=1")
  [[ "$FORCE" == "1" ]] && deploy_env+=("FORCE=1")
  for name in "${DEPLOY_ENV_PASSTHROUGH[@]}"; do
    [[ -n "${!name:-}" ]] && deploy_env+=("${name}=${!name}")
  done
  return 0
}

# Launch deploy.sh DETACHED under systemd, output tee'd to a timestamped log.
# --collect reaps the transient unit when it exits; --pty streams live output
# while keeping the run attached to systemd (not our SSH session), so an SSH
# disconnect can never kill a half-finished deploy. The env prefix injects
# deploy_env (PHASE1_ONLY/FORCE and the forwarded knobs); the log file survives
# for post-mortem. ${deploy_env[@]+...} makes the empty-array expansion safe
# under `set -u`.
# -p OOMPolicy=continue (systemd.service(5), systemd >= 243; Ubuntu 24.04 has 255):
# when the kernel OOM-kills ONE process of the unit — a test of Phase 1, say — systemd
# leaves the rest of it running. The default (DefaultOOMPolicy=stop) stopped the whole
# vpn-bot-deploy.service on 2026-12-04, deploy.sh with it, and no result line was
# ever printed. deploy.sh limits its tests in a scope of their own besides; this is
# the net under everything else it runs.
launch_deploy() {
  local ts log_file
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  log_file="${LOG_DIR%/}/deploy-${ts}.log"
  echo "redeploy: launching ${DEPLOY_UNIT} (log: ${log_file})"
  echo "redeploy:   deploy.sh env: ${deploy_env[*]:-<none>}"
  if [[ "$REDEPLOY_ATTACH" == "pipe" ]]; then
    systemd-run --unit="$DEPLOY_UNIT" --collect --wait --pipe --quiet -p OOMPolicy=continue \
      env ${deploy_env[@]+"${deploy_env[@]}"} \
      bash -c "set -o pipefail; bash ${TMP_DEPLOY} 2>&1 | tee ${log_file}"
    return
  fi
  systemd-run --unit="$DEPLOY_UNIT" --collect --pty -p OOMPolicy=continue \
    env ${deploy_env[@]+"${deploy_env[@]}"} \
    bash -c "bash ${TMP_DEPLOY} 2>&1 | tee ${log_file}"
}

# ROLLBACK_ARCHIVE is the bare name of a deploy backup (deploy.sh checks it again, and
# that it is in BACKUP_DIR); anything else stops here, before any work.
check_rollback_archive() {
  [[ -z "${ROLLBACK_ARCHIVE:-}" ]] && return 0
  [[ "$ROLLBACK_ARCHIVE" =~ ^backup-[0-9a-f]{7,40}-[0-9]{8}T[0-9]{6}\.tar\.gz$ ]] && return 0
  echo "redeploy: refusing to run — ROLLBACK_ARCHIVE must be the name of a deploy backup (backup-<tag>-<YYYYmmddTHHMMSS>.tar.gz), got '${ROLLBACK_ARCHIVE}'" >&2
  return 1
}

# REDEPLOY_ATTACH is one of two words; a typo must not silently pick the default.
check_attach() {
  case "$REDEPLOY_ATTACH" in
    pty|pipe) return 0 ;;
  esac
  echo "redeploy: refusing to run — REDEPLOY_ATTACH must be pty or pipe, got '${REDEPLOY_ATTACH}'" >&2
  return 1
}

# --------------------------------------------------------------------------- #
# Run origin/main's copy of THIS file, not the checkout's.
# --------------------------------------------------------------------------- #
# deploy.sh comes from origin/main (step 5), but the wrapper that runs is the copy
# in the checkout. On a host whose tree lags behind origin/main — a relay sitting
# on a release tag, any host not deployed for a while — that copy is older, and a
# name added to DEPLOY_ENV_PASSTHROUGH since is dropped without a word (only an
# unknown ALLOW_* is refused): a relay on 1a87f67 ran
# `DEPLOY_REF=main bash scripts/redeploy.sh` and got `deploy.sh env: <none>`.
#
# So, right after the fetch, the running file ($1) is compared byte for byte with
# origin/main's. When they differ, origin/main's copy is written to a private
# temp file (mktemp, 0700) and exec'd with the same arguments and environment,
# plus REDEPLOY_REEXEC=1, which stops that run from re-executing again (a push
# landing between the two fetches must not start a loop), and
# REDEPLOY_REEXEC_FILE=<the temp file>, which that run deletes as it starts.
#
# When origin/main's copy cannot be used (no such path, git fails, empty, does not
# parse), this copy carries on with a WARN: a deploy is never refused over its
# wrapper.
reexec_from_origin_main() {
  local self="$1" tmp="" sha="" err="" why=""
  shift
  [[ "${REDEPLOY_REEXEC:-0}" == "1" ]] && return 0
  if ! sha="$(git rev-parse --verify --quiet --short 'origin/main^{commit}' 2>/dev/null)"; then
    why="origin/main does not resolve"
  elif ! tmp="$(mktemp "${TMPDIR:-/tmp}/redeploy.XXXXXXXX")"; then
    tmp=""
    why="cannot create a temp file"
  elif ! err="$(git show "${sha}:scripts/redeploy.sh" 2>&1 >"$tmp")"; then
    why="git show ${sha}:scripts/redeploy.sh failed: ${err%%$'\n'*}"
  elif [[ ! -s "$tmp" ]]; then
    why="origin/main's scripts/redeploy.sh (${sha}) is empty"
  elif ! "$BASH" -n "$tmp" 2>/dev/null; then
    why="origin/main's scripts/redeploy.sh (${sha}) does not parse (bash -n)"
  fi
  if [[ -n "$why" ]]; then
    [[ -n "$tmp" ]] && rm -f -- "$tmp"
    {
      echo "redeploy: WARN: cannot run origin/main's copy of this wrapper — ${why}"
      echo "redeploy: WARN:   continuing with THIS copy (${self}): a name added to DEPLOY_ENV_PASSTHROUGH after it was written is NOT forwarded — check the 'deploy.sh env:' line below"
    } >&2
    return 0
  fi
  if [[ -f "$self" ]] && cmp -s "$self" "$tmp"; then
    rm -f -- "$tmp"
    return 0
  fi
  chmod 0700 "$tmp"
  echo "redeploy: re-exec from origin/main (${sha})"
  export REDEPLOY_REEXEC=1 REDEPLOY_REEXEC_FILE="$tmp"
  exec "$BASH" "$tmp" "$@"
}

# --------------------------------------------------------------------------- #
# Test seam: tests/test_redeploy_env_passthrough.py and tests/test_redeploy_reexec.py
# SOURCE this file with REDEPLOY_SELFTEST=1 and drive the functions above with
# systemd-run stubbed.
# Run (not sourced) with it set, the wrapper refuses instead of turning a
# redeploy into a silent no-op. Never set it in production.
# --------------------------------------------------------------------------- #
if [[ "${REDEPLOY_SELFTEST:-0}" == "1" ]]; then
  return 0 2>/dev/null || { echo "redeploy: REDEPLOY_SELFTEST=1 is a test seam for sourcing this file — refusing to run" >&2; exit 1; }
fi

# The file this run executes, made absolute before step 2 changes directory, for
# the comparison with origin/main's copy in step 3a. A run that step 3a started
# executes from a temp file: delete it now — bash holds it open and reads on from
# the descriptor. Only that exact file, never the checkout's copy.
# (Read from stdin there is no file: BASH_SOURCE is empty, the comparison fails
# and origin/main's copy runs.)
REDEPLOY_SELF="${BASH_SOURCE[0]:-}"
[[ "$REDEPLOY_SELF" == /* ]] || REDEPLOY_SELF="${PWD}/${REDEPLOY_SELF}"
if [[ "${REDEPLOY_REEXEC:-0}" == "1" && -n "${REDEPLOY_REEXEC_FILE:-}" && "$REDEPLOY_REEXEC_FILE" == "${BASH_SOURCE[0]:-}" ]]; then
  rm -f -- "$REDEPLOY_REEXEC_FILE"
fi

# --------------------------------------------------------------------------- #
# 0. Refuse an unknown ALLOW_* before anything else — before the root guard, the
#    fetch or the launch — so a typo never costs a deploy run that then stops on
#    the gate the flag was meant to open.
# --------------------------------------------------------------------------- #
check_allow_env || exit 1
check_mode_env || exit 1
check_attach || exit 1
check_rollback_archive || exit 1

# --------------------------------------------------------------------------- #
# 1. Root guard. deploy.sh stops the bot and writes under /etc, /usr/local/sbin,
#    and the systemd manager — all of which require root.
# --------------------------------------------------------------------------- #
[[ "${EUID}" -eq 0 ]] || { echo "redeploy: run as root (sudo bash scripts/redeploy.sh)" >&2; exit 1; }

# --------------------------------------------------------------------------- #
# 2. Operate from the production checkout (deploy.sh is fetched from its remote).
# --------------------------------------------------------------------------- #
cd "$APP_DIR" || { echo "redeploy: APP_DIR ${APP_DIR} not found" >&2; exit 1; }

# --------------------------------------------------------------------------- #
# 3. Fetch the latest origin/main only (the one branch we deploy), not the world.
# --------------------------------------------------------------------------- #
# A version rollback (ROLLBACK_ARCHIVE) needs no network and must not run code newer
# than the one that wrote the backups: no fetch, no re-exec, HEAD's deploy.sh (step 5).
if [[ -n "${ROLLBACK_ARCHIVE:-}" ]]; then
  echo "redeploy: version rollback to the revision of ${ROLLBACK_ARCHIVE} — no fetch; HEAD's deploy.sh runs"
else
  echo "redeploy: fetching origin/main"
  git fetch origin main
fi

# --------------------------------------------------------------------------- #
# 3a. Run origin/main's copy of this wrapper, not the checkout's — the knobs it
#     forwards are origin/main's (reexec_from_origin_main above). When the two
#     differ it prints one line and does not return; when origin/main's copy
#     cannot be read it WARNs and this copy goes on.
# --------------------------------------------------------------------------- #
[[ -n "${ROLLBACK_ARCHIVE:-}" ]] || reexec_from_origin_main "$REDEPLOY_SELF" "$@"

# --------------------------------------------------------------------------- #
# 4. Show where the host stands relative to the tip we are about to deploy, and
#    spell out what will happen given CHECK / FORCE when they already match.
# --------------------------------------------------------------------------- #
host_head="$(git rev-parse --short HEAD)"
origin_head="$(git rev-parse --short origin/main 2>/dev/null || echo '?')"
echo "redeploy: host HEAD=${host_head}  origin/main=${origin_head}"
if [[ -z "${ROLLBACK_ARCHIVE:-}" && "$host_head" == "$origin_head" ]]; then
  if   [[ "$CHECK" == "1" ]]; then echo "redeploy: host already at origin/main — CHECK=1 runs Phase 1 anyway (no mutations)"
  elif [[ "$FORCE" == "1" ]]; then echo "redeploy: host already at origin/main — FORCE=1 will redeploy anyway"
  else echo "redeploy: host already at origin/main — deploy.sh will no-op (use FORCE=1 to redeploy)"
  fi
fi

# --------------------------------------------------------------------------- #
# 5. Take deploy.sh FROM tip-of-main, never the (possibly stale) working tree.
#    The script is designed to deploy itself from origin/main, so it must be the
#    origin/main copy that runs — reading it out of the checkout could execute an
#    older deploy.sh than the one being deployed.
# --------------------------------------------------------------------------- #
check_no_deploy_running || exit 1
if [[ -n "${ROLLBACK_ARCHIVE:-}" ]]; then
  echo "redeploy: extracting deploy.sh from HEAD -> ${TMP_DEPLOY}"
  write_deploy_sh HEAD
else
  echo "redeploy: extracting deploy.sh from origin/main -> ${TMP_DEPLOY}"
  write_deploy_sh origin/main
fi

# --------------------------------------------------------------------------- #
# 6. Build deploy.sh's environment: CHECK/FORCE plus the allowlisted knobs
#    (build_deploy_env above).
# --------------------------------------------------------------------------- #
build_deploy_env

# --------------------------------------------------------------------------- #
# 7. Clear any lingering "failed" state from a previous run of the transient
#    unit — systemd refuses to start a unit name still in the failed state.
#    reset-failed is a no-op when the name is clean, so it is always safe first.
# --------------------------------------------------------------------------- #
systemctl reset-failed "$DEPLOY_UNIT" 2>/dev/null || true

# --------------------------------------------------------------------------- #
# 8. Launch deploy.sh detached (launch_deploy above). The `deploy.sh env:` line it
#    prints names every forwarded variable, so a CHECK=1 report already shows
#    whether a flag will reach the real run too.
# --------------------------------------------------------------------------- #
launch_deploy
