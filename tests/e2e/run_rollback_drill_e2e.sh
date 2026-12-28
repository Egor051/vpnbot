#!/usr/bin/env bash
#
# The ROLLBACK DRILL on a REAL systemd host, as root (docs/version-rollback.md).
# Run by the `rollback-drill-e2e` job of .github/workflows/ci.yml on a fresh
# ubuntu-24.04 runner VM; never run it on a host you care about — it installs the bot
# into /opt/vpn-service and deploys over it.
#
#   sudo MOCK_PYTHON=/path/to/python-with-aiohttp bash tests/e2e/run_rollback_drill_e2e.sh
#
# The code under test (A) is installed by scripts/install.sh; the host then follows a
# drill origin (a bare repository whose main is A). B = A + a break that fires only while
# /etc/vpn-bot/rollback-drill-break exists, in main.py's __main__ block (no test imports
# it, so Phase 1's gate passes on B), minus nearly every tests/test_*.py: the whole suite is
# the CI job `tests`, the drill needs Phase 1's own path — the worktree, the venv, ruff,
# compileall, pytest in its scope, the stamp — and no gate but pytest reads those files
# (tests/test_rollback_drill.py). The runner's own state that a server never has is put
# aside first and back at exit: its passwordless sudo, and the resolved drop-in some runners
# carry (tests/e2e/runner_resolved.sh). Phases, each one a hard assertion:
#   1. CHECK=1 of B: the whole read-only Phase 1, B's tests — the stamp the deploys use.
#   2. THE DRILL: the marker set, the deploy of B breaks in the health poll (the bot does
#      not stay up) → deploy.sh rolls back: ROLLBACK REPORT, the result line, the tree on A
#      (local main), the bot back on A — active, staying up, answering —, the DB the same.
#   3. The marker removed, the deploy of B is DEPLOY OK; its backup's .meta holds A.
#   4. «↩️ Откатить версию» through the wizard's launcher, as the bot runs it: the list
#      (plan, archive="") shows that backup, A, the DB kept; the plan of it; apply →
#      succeeded: the tree on A, the bot running A, the DB the same.
#   5. CI's verdict: up to here origin is a directory, so nobody asks GitHub and B's tests run on
#      this host. Now origin is Egor051/vpnbot on github.com (its fetch goes to the drill origin
#      through core.sshCommand) and api.github.com is a server of this script on loopback
#      (tests/e2e/mock_github_api.py). For C = B + an empty commit CI still runs: the deploy stops
#      with ci_pending and changes nothing. Then CI is green: the suite is skipped, the smoke and
#      the migration of a copy of the live database run, DEPLOY OK. Both are timed on one CPU.

set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
INSTALL_SH="${REPO_ROOT}/scripts/install.sh"
MOCK_PYTHON="${MOCK_PYTHON:?MOCK_PYTHON must point at a python with aiohttp}"
MOCK_PORT="${MOCK_PORT:-8081}"
MOCK="http://127.0.0.1:${MOCK_PORT}"
TOKEN="7000000001:AAE2e$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)"
USER_ID=727272
APP_DIR=/opt/vpn-service
ORIGIN=/var/tmp/rollback-drill-origin.git
MARKER=/etc/vpn-bot/rollback-drill-break
WIZARD=/usr/local/sbin/vpn-bot-wizard
STATE=/var/lib/vpn-bot-wizard
WORK=/var/tmp/rollback-drill   # kept for the job's diagnostics on failure
MOCK_PID=""
GITHUB="${WORK}/github"        # the mock of GitHub's API: its pair, its answer, what it was asked
GITHUB_IP=127.0.0.77           # nothing of the runner's own listens there (its proxy: 127.0.0.2)
GITHUB_PID=""

step() { printf '\n=== %s\n' "$*"; }
fail() { printf 'E2E FAILURE: %s\n' "$*" >&2; exit 1; }

# shellcheck source=tests/e2e/runner_resolved.sh
. "${REPO_ROOT}/tests/e2e/runner_resolved.sh"

SUDOERS_STASH="${WORK}/sudoers.d"
RESOLVED_STASH="${WORK}/resolved.conf.d"
cleanup() {
  [[ -n "$MOCK_PID" ]] && kill "$MOCK_PID" 2>/dev/null || true
  [[ -n "$GITHUB_PID" ]] && kill "$GITHUB_PID" 2>/dev/null || true
  sed -i "/^${GITHUB_IP} /d" /etc/hosts || true
  if [[ -e /usr/local/share/ca-certificates/vpnbot-drill-ca.crt ]]; then
    rm -f /usr/local/share/ca-certificates/vpnbot-drill-ca.crt
    update-ca-certificates --fresh >/dev/null 2>&1 || true
  fi
  # The runner's own sudo grants back (the job's later steps use sudo).
  if [[ -d "$SUDOERS_STASH" ]]; then
    cp -a "$SUDOERS_STASH"/. /etc/sudoers.d/ 2>/dev/null || true
  fi
  # The runner's own resolved drop-in back, if it had one (runner_resolved.sh).
  runner_resolved_back "$RESOLVED_STASH" || true
}
trap cleanup EXIT

[[ "${EUID}" -eq 0 ]] || fail "run as root"
[[ ! -e "$APP_DIR" ]] || fail "$APP_DIR already exists — this must run on a fresh VM"
rm -rf "$WORK"
install -d -m 0700 "$WORK"

export INSTALL_REPO="file://${REPO_ROOT}"
export INSTALL_REF
INSTALL_REF="$(git -C "$REPO_ROOT" rev-parse HEAD)"
export TELEGRAM_API_BASE="$MOCK"
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'

mock_get() { curl -fsS --max-time 5 "${MOCK}/_control/$1"; }
inject() {
  curl -fsS --max-time 5 -H 'Content-Type: application/json' \
    -d "{\"user_id\": $1, \"text\": \"$2\"}" "${MOCK}/_control/inject" >/dev/null
}
# The bot polls past every injected update: it is alive and answering.
wait_delivered() {
  local deadline=$((SECONDS + 60))
  while (( SECONDS < deadline )); do
    if mock_get delivered | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d["confirmed"] >= d["queued"] else 1)'; then
      return 0
    fi
    sleep 0.5
  done
  fail "the bot did not confirm the injected updates (it is not polling)"
}
db_rows() {
  python3 - <<'PY'
import sqlite3
conn = sqlite3.connect("file:/opt/vpn-service/data/vpn.db?mode=ro", uri=True)
print(conn.execute("SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()[0],
      conn.execute("SELECT count(*) FROM users").fetchone()[0])
PY
}
head_sha() { git -C "$APP_DIR" rev-parse HEAD; }
on_main() { [[ "$(git -C "$APP_DIR" symbolic-ref -q --short HEAD)" == main ]]; }
# The bot is up and stays up: active, and its restart counter does not move for 15 s.
assert_bot_stays_up() {
  local n1 n2
  [[ "$(systemctl is-active vpn-bot.service)" == active ]] || fail "vpn-bot.service is not active"
  n1="$(systemctl show -p NRestarts --value vpn-bot.service)"
  sleep 15
  n2="$(systemctl show -p NRestarts --value vpn-bot.service)"
  [[ "$(systemctl is-active vpn-bot.service)" == active && "$n1" == "$n2" ]] \
    || fail "vpn-bot.service does not stay up (NRestarts ${n1} -> ${n2})"
}
redeploy() {  # env knobs as arguments; output in $WORK/$1.out, rc echoed
  local name="$1" rc
  shift
  set +e
  env "$@" REDEPLOY_ATTACH=pipe bash "$APP_DIR/scripts/redeploy.sh" >"${WORK}/${name}.out" 2>&1
  rc=$?
  set -e
  echo "$rc"
}
# A run of the wizard's launcher, waited for its {"event": "finished"} (≤ $3 s).
wizard_phase() {  # mode run phase timeout [--param k=v]...
  local mode="$1" run="$2" phase="$3" timeout="$4" deadline
  shift 4
  "$WIZARD" launch --mode "$mode" --run "$run" --phase "$phase" "$@" || fail "launch ${mode} #${run} ${phase} refused"
  deadline=$((SECONDS + timeout))
  while (( SECONDS < deadline )); do
    if [[ "$(grep -c '"event": "finished"' "${STATE}/${run}.status" 2>/dev/null || true)" -ge "$( [[ "$phase" == plan ]] && echo 1 || echo 2)" ]]; then
      return 0
    fi
    sleep 3
  done
  fail "wizard run #${run} (${phase}) did not finish within ${timeout}s"
}
last_event() {  # run event → the last such JSON line
  grep "\"event\": \"$2\"" "${STATE}/$1.status" | tail -n1
}

# --------------------------------------------------------------------------- #
step "setup: the runner's own resolved drop-in put aside (tests/e2e/runner_resolved.sh)"
# Some runners carry 90-egress-proxy.conf (DNS=), which beats the repo's 10-vpn-bot.conf: Phase 1
# would rightly stop on «BEATEN resolved Resolve.DNS» on those runners only. That exact file, and
# nothing else, is put aside first — before apt and pip need DNS — and back at exit (cleanup).
runner_resolved_aside "$RESOLVED_STASH" \
  || fail "the runner's ${RUNNER_RESOLVED_DROPIN} could not be put aside with DNS still working (above) — it is in place"

step "setup: the tools deploy.sh needs on a VPS (sqlite3, ufw, sshd), the mock Bot API"
# The runner VM's own passwordless sudo (cloud-init's 90-cloud-init-users, NOPASSWD: ALL) is
# what deploy.sh's sudoers audit refuses on a server — rightly. This script runs as root and
# needs no sudo: those files are put aside while it runs and back at its exit (cleanup).
install -d -m 0700 "$SUDOERS_STASH"
for f in /etc/sudoers.d/*; do
  [[ -f "$f" ]] || continue
  case "${f##*/}" in README | vpn-bot*) continue ;; esac
  mv "$f" "$SUDOERS_STASH/"
done
DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -y -qq --no-install-recommends \
  sqlite3 ufw openssh-server >/dev/null
systemctl enable --now ssh.socket 2>/dev/null || systemctl enable --now ssh.service
MOCK_BOT_TOKEN="$TOKEN" "$MOCK_PYTHON" "${REPO_ROOT}/tests/e2e/mock_telegram_api.py" --port "$MOCK_PORT" \
  >"${WORK}/mock.log" 2>&1 &
MOCK_PID=$!
for _ in $(seq 1 50); do mock_get health >/dev/null 2>&1 && break; sleep 0.2; done
mock_get health >/dev/null || fail "mock did not come up"

step "install A (the commit under test)"
printf '1\n%s\n' "$TOKEN" | bash "$INSTALL_SH" >"${WORK}/install.out" 2>"${WORK}/install.err" \
  || { cat "${WORK}/install.err"; fail "install.sh failed"; }
[[ "$(systemctl is-active vpn-bot.service)" == active ]] || fail "the installed bot is not active"
A="$(head_sha)"
[[ "$A" == "$INSTALL_REF" ]] || fail "the install is at ${A}, not ${INSTALL_REF}"

step "the host follows a drill origin whose main is A; local main"
git init -q --bare -b main "$ORIGIN"   # its HEAD names main: a clone checks it out
git -C "$APP_DIR" push -q "$ORIGIN" "${A}:refs/heads/main"
git -C "$APP_DIR" remote set-url origin "$ORIGIN"
git -C "$APP_DIR" fetch -q origin main
git -C "$APP_DIR" checkout -q -B main origin/main
dirty="$(git -C "$APP_DIR" status --porcelain)"
[[ -z "$dirty" ]] || fail "the installed checkout is not clean: ${dirty}"

# What B keeps of tests/test_*.py: the guard of the very block the break goes into, and the
# suite of the stamp, which sources deploy.sh — here under the environment of a real deploy.
B_TESTS=(test_optimize_guard.py test_deploy_phase1_stamp.py)
B_TESTS_MAX=200

step "B: A + a break that fires only while ${MARKER} exists, with ${#B_TESTS[@]} of the test files"
git clone -q -b main "$ORIGIN" "${WORK}/src"
for name in "${B_TESTS[@]}"; do
  [[ -f "${WORK}/src/tests/${name}" ]] || fail "tests/${name} is gone — B needs another test in its place"
done
git -C "${WORK}/src" ls-files -z -- 'tests/test_*.py' \
  | grep -zvxF "$(printf 'tests/%s\n' "${B_TESTS[@]}")" \
  | xargs -0 git -C "${WORK}/src" rm -q --
python3 - "${WORK}/src/main.py" <<'PY'
import sys
from pathlib import Path
path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
# After the -O guard: tests/test_optimize_guard.py requires refuse_optimized to be the
# first statement of the block, and B's Phase 1 runs that test.
anchor = 'if __name__ == "__main__":\n    refuse_optimized("vpn-bot (main.py)")\n'
assert text.count(anchor) == 1
drill = ('    if __import__("os").path.exists("/etc/vpn-bot/rollback-drill-break"):  # the CI rollback drill\n'
         '        raise SystemExit("rollback drill: this build refuses to start")\n')
path.write_text(text.replace(anchor, anchor + drill), encoding="utf-8")
PY
git -C "${WORK}/src" -c user.name=drill -c user.email=drill@example.invalid commit -qam "rollback drill: a build that breaks on start"
git -C "${WORK}/src" push -q origin main
B="$(git -C "${WORK}/src" rev-parse HEAD)"

# --------------------------------------------------------------------------- #
step "1. CHECK=1 of B: Phase 1 with its tests (the stamp the deploys below use)"
rc="$(redeploy check CHECK=1)"
grep -vE '^[.FEsxX]+ *(\[ *[0-9]+%\])?$' "${WORK}/check.out" | tail -n 60
if [[ "$rc" != 0 ]] || ! grep -q 'Phase 1 stamp written' "${WORK}/check.out"; then
  # Every gate Phase 1 reported, then its report.
  grep -E '\[deploy\]\[(WARN|FAIL)\]|would stop|Phase 1 stamp' "${WORK}/check.out" || true
  sed -n '/===== PHASE 1 REPORT/,$p' "${WORK}/check.out"
  [[ "$rc" == 0 ]] || fail "CHECK=1 of B failed (exit ${rc})"
  fail "Phase 1 was not fully green: no stamp"
fi
[[ "$(head_sha)" == "$A" ]] || fail "CHECK=1 moved the tree"
total="$(sed -nE 's/^\[deploy:tests total=([0-9]+)\]$/\1/p' "${WORK}/check.out" | tail -n1)"
[[ -n "$total" ]] || fail "CHECK=1 of B named no number of tests"
(( total > 0 && total < B_TESTS_MAX )) \
  || fail "Phase 1 ran ${total} tests of B, not a handful (1..$((B_TESTS_MAX - 1)))"
echo "Phase 1 ran ${total} tests of B"

# --------------------------------------------------------------------------- #
step "2. THE DRILL: the deploy of B breaks in the health poll and rolls back to A"
read -r schema_before users_before <<<"$(db_rows)"
install -d -m 0755 /etc/vpn-bot
: >"$MARKER"
rc="$(redeploy drill)"
tail -n 60 "${WORK}/drill.out"
[[ "$rc" != 0 ]] || fail "the broken deploy reported success"
grep -q '===== ROLLBACK REPORT =====' "${WORK}/drill.out" || fail "no ROLLBACK REPORT"
grep -qE '\[deploy:result failed step=(restart|verify) reason=rolled_back\]' "${WORK}/drill.out" \
  || fail "the result line does not say: rolled back in the health poll"
grep -qE 'did not become active within|restart-loop detected|did not stay up for [0-9]+s after the start|restarted [0-9]+ time\(s\) during the schema wait|in failed state during the schema wait' \
  "${WORK}/drill.out" || fail "the rollback's reason is not the health poll's"
grep -q 'skip tests' "${WORK}/drill.out" || fail "the deploy did not use the stamp of the CHECK"
[[ "$(head_sha)" == "$A" ]] || fail "the tree is at $(head_sha), not A"
on_main || fail "the tree is not on local main after the rollback"
grep -q 'rollback-drill-break' "$APP_DIR/main.py" && fail "main.py is still B's"
assert_bot_stays_up   # the marker is still there: only A ignores it
[[ "$(db_rows)" == "${schema_before} ${users_before}" ]] || fail "the DB changed: $(db_rows), was ${schema_before} ${users_before}"
inject "$USER_ID" "/start"
wait_delivered
drill_backup="$(grep -oE '/var/backups/vpn-bot/backup-[0-9a-f]+-[0-9T]+\.tar\.gz' "${WORK}/drill.out" | head -n1)"
[[ -n "$drill_backup" ]] || fail "the drill's backup is not named"
grep -qx "prev_sha=${A}" "${drill_backup%.tar.gz}.meta" || fail "the drill's backup .meta does not hold A"

# --------------------------------------------------------------------------- #
step "3. the marker removed: the deploy of B is DEPLOY OK"
rm -f "$MARKER"
rc="$(redeploy deploy)"
tail -n 30 "${WORK}/deploy.out"
[[ "$rc" == 0 ]] || fail "the deploy of B failed (exit ${rc})"
grep -q '===== DEPLOY OK =====' "${WORK}/deploy.out" || fail "no DEPLOY OK"
grep -q 'origin is not a repository on github.com: CI has no verdict' "${WORK}/check.out" \
  || fail "B's tests ran here for another reason than the origin"
[[ "$(head_sha)" == "$B" ]] || fail "the tree is not at B"
assert_bot_stays_up
backup="$(sed -nE 's/^  backup +: (.*)$/\1/p' "${WORK}/deploy.out" | tail -n1)"
[[ -f "$backup" ]] || fail "DEPLOY OK names no backup"
grep -qx "prev_sha=${A}" "${backup%.tar.gz}.meta" || fail "the deploy's backup .meta does not hold A"
name="$(basename "$backup" .tar.gz)"

# --------------------------------------------------------------------------- #
step "4. «↩️ Откатить версию» through the wizard: the list, the plan, apply"
read -r schema_before users_before <<<"$(db_rows)"
wizard_phase rollback 900001 plan 300
listing="$(last_event 900001 backups)"
printf '%s\n' "$listing"
python3 - "$listing" "$name" "${A:0:7}" <<'PY' || fail "the list does not offer the backup of A with the DB kept"
import json, sys
event, name, version = json.loads(sys.argv[1]), sys.argv[2], sys.argv[3]
picked = [b for b in event["backups"] if b["name"] == name]
assert picked and picked[0]["eligible"] and picked[0]["db"] == "keep" and picked[0]["version"] == version, event
PY
wizard_phase rollback 900002 plan 900 --param "archive=${name}"
grep -q '"outcome": "planned"' "${STATE}/900002.status" || { cat "${STATE}/900002.status"; fail "the plan failed"; }
last_event 900002 plan | grep -q '"db": "keep"' || fail "the plan does not say the DB is kept"
wizard_phase rollback 900002 execute 2400 --param "archive=${name}"
tail -n 5 "${STATE}/900002.status"
[[ "$(grep '"event": "finished"' "${STATE}/900002.status" | tail -n1 | grep -o '"outcome": "[a-z_]*"')" == '"outcome": "succeeded"' ]] \
  || { tail -n 80 /var/log/vpn-bot-wizard/900002.log; fail "the wizard's rollback did not succeed"; }
grep -q 'ROLLBACK OK' /var/log/vpn-bot-wizard/900002.log || fail "the run's log has no ROLLBACK OK"
# deploy.sh's own words (version_rollback_phase1): A's whole suite is not run for a way back.
grep -qF '[deploy:skip tests] a version rollback goes back to a revision this host ran' /var/log/vpn-bot-wizard/900002.log \
  || fail "the rollback does not say that it skips the tests"
if grep -qF '[deploy:tests total=' /var/log/vpn-bot-wizard/900002.log; then
  fail "the rollback ran the tests of A"
fi
[[ "$(head_sha)" == "$A" ]] || fail "the tree is at $(head_sha), not A, after the wizard's rollback"
on_main || fail "the tree is not on local main after the wizard's rollback"
assert_bot_stays_up
[[ "$(db_rows)" == "${schema_before} ${users_before}" ]] || fail "the DB changed: $(db_rows), was ${schema_before} ${users_before}"
inject "$USER_ID" "/start"
wait_delivered

# --------------------------------------------------------------------------- #
step "5. CI's verdict: origin on github.com, GitHub's API played on ${GITHUB_IP}"
git -C "${WORK}/src" -c user.name=drill -c user.email=drill@example.invalid commit -q --allow-empty -m "rollback drill: a commit CI has tested"
git -C "${WORK}/src" push -q origin main
C="$(git -C "${WORK}/src" rev-parse HEAD)"
install -d -m 0700 "$GITHUB"
github() { python3 "${REPO_ROOT}/tests/e2e/mock_github_api.py" "$@"; }
github pki "$GITHUB"
printf '%s api.github.com\n' "$GITHUB_IP" >>/etc/hosts
github say "$GITHUB" "$C" in_progress
python3 "${REPO_ROOT}/tests/e2e/mock_github_api.py" serve "$GITHUB" "$GITHUB_IP" >"${WORK}/github.log" 2>&1 &
GITHUB_PID=$!
printf '#!/bin/bash\n# git runs: <this> git@github.com "git-upload-pack ..."\nexec git-upload-pack %q\n' "$ORIGIN" >"${WORK}/ssh"
chmod 0755 "${WORK}/ssh"
git -C "$APP_DIR" config core.sshCommand "${WORK}/ssh"
git -C "$APP_DIR" config ssh.variant simple
git -C "$APP_DIR" remote set-url origin git@github.com:Egor051/vpnbot.git
for _ in $(seq 1 50); do
  [[ -n "$(ss -Hltn "src ${GITHUB_IP}:443")" ]] && break
  sleep 0.2
done

step "5a. CI still runs for C: the deploy stops and changes nothing"
invocation="$(systemctl show -p InvocationID --value vpn-bot.service)"
rc="$(redeploy pending)"
tail -n 12 "${WORK}/pending.out"
[[ "$rc" != 0 ]] || fail "a deploy went on while CI still runs"
grep -qxF '[deploy:result failed step=tests reason=ci_pending]' "${WORK}/pending.out" || fail "the result line does not say ci_pending"
grep -qF '[deploy:stop ci_pending] {"file":"https://github.com/Egor051/vpnbot/actions/runs/4242"' "${WORK}/pending.out" \
  || fail "no stop line with the link to the run"
[[ "$(head_sha)" == "$A" ]] || fail "the tree moved"
[[ "$(systemctl show -p InvocationID --value vpn-bot.service)" == "$invocation" ]] || fail "the bot was restarted"

step "5b. CI is green for C: no suite, the smoke, the migration of a copy, DEPLOY OK"
github say "$GITHUB" "$C" completed success
read -r schema_before users_before <<<"$(db_rows)"
rc="$(redeploy green)"
grep -E '^\[deploy:(step|skip|warn|result)|smoke: |database: |^  (tests|database) +:' "${WORK}/green.out" || true
tail -n 30 "${WORK}/green.out"
[[ "$rc" == 0 ]] || fail "the deploy of C failed (exit ${rc})"
grep -q '===== DEPLOY OK =====' "${WORK}/green.out" || fail "no DEPLOY OK"
grep -qxF "[deploy:skip tests] CI green: run 4242, commit ${C:0:12}" "${WORK}/green.out" || fail "the tests were not skipped on CI's word"
if grep -q '\[deploy:tests total=' "${WORK}/green.out"; then fail "the tests of C ran on this host"; fi
grep -qE 'smoke: OK in [0-9]+ s — [0-9]+ modules load' "${WORK}/green.out" || fail "the smoke did not run"
grep -qE 'database: the new version migrates a copy of it: schema ([0-9]+) -> \1, integrity ok' "${WORK}/green.out" \
  || fail "the migration of a copy of the database did not run"
[[ "$(head_sha)" == "$C" ]] || fail "the tree is not at C"
assert_bot_stays_up
[[ "$(db_rows)" == "${schema_before} ${users_before}" ]] || fail "the DB changed: $(db_rows), was ${schema_before} ${users_before}"
[[ "$(grep -c "head_sha=${C}&" "${GITHUB}/asked")" == 2 ]] || { cat "${GITHUB}/asked"; fail "GitHub was not asked once per deploy"; }
left="$(find /var/lib/vpn-bot-deploy -maxdepth 1 -name '.db-check.*')"
[[ -z "$left" ]] || fail "a copy of the live database is left: ${left}"
inject "$USER_ID" "/start"
wait_delivered

step "5c. how long both take on one CPU, from a checkout without a single .pyc"
git clone -q "$ORIGIN" "${WORK}/fresh"
sqlite3 "$APP_DIR/data/vpn.db" ".backup '${WORK}/copy.db'"
taskset -c 0 python3 - /var/lib/vpn-bot-deploy/.venv-test/bin/python "${WORK}/fresh" "${WORK}/copy.db" <<'PY' || fail "too slow for a host with one CPU"
import resource
import subprocess
import sys
import time

python, checkout, copy = sys.argv[1:]
env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}
# The smaller one first: the peak of RUSAGE_CHILDREN is the greatest child's.
for name, script, args in (("migration", "db-migration-check.py", [checkout, copy]), ("smoke", "phase1-smoke.py", ["imports", checkout])):
    began = time.monotonic()
    said = subprocess.run([python, "-I", f"{checkout}/deploy/{script}", *args], cwd=checkout, env=env, check=True,
                          stdout=subprocess.PIPE, text=True).stdout.splitlines()[-1]
    took, peak = time.monotonic() - began, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024
    print(f"one CPU: {name} {took:.1f} s, peak {peak} MB: {said}")
    assert took < 120, name
PY

step "ALL ROLLBACK DRILL CHECKS PASSED"
