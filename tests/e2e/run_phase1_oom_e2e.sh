#!/usr/bin/env bash
#
# Phase 1's pytest in a cgroup of its own, with a memory limit, on a REAL systemd host
# and kernel, as root (scripts/deploy.sh «Phase 1's pytest in a cgroup of its own»).
# Run by the `phase1-oom-e2e` job of .github/workflows/ci.yml on a fresh ubuntu-24.04
# runner VM; never run it on a host you care about — it OOM-kills on purpose.
#
#   sudo E2E_PYTHON=/path/to/python-with-pytest bash tests/e2e/run_phase1_oom_e2e.sh
#
# deploy.sh's own functions drive a tiny pytest project (through the DEPLOY_SELFTEST seam,
# with the REAL cgroup root and /proc/self/cgroup), inside a transient service started the
# way scripts/redeploy.sh starts vpn-bot-deploy. Phases, each one a hard assertion:
#   1. A healthy run: the tests run in a scope of their own with MemoryMax=640M,
#      MemorySwapMax=512M (the kernel shows both), at oom_score_adj 1000; [deploy:result ok];
#      no scope is left behind.
#   2. A test that eats memory, limit 256M + 128M swap: the KERNEL kills it in its own
#      cgroup (CONSTRAINT_MEMCG, never a global OOM), deploy.sh lives on and stops with
#      reason=tests_oom — the test that was running, the limit, the peak; no re-run; a
#      canary service (production's stand-in) is untouched; the bot's parser reads it.
#   3. The same while collecting the tests: stopped before the full run.
#   4. `systemctl stop` of the deploy unit takes the test scope down with it (BindsTo).
#   5. The 2026-12-04 mechanism: a unit with OOMPolicy=stop is stopped by systemd when one
#      of its processes is OOM-killed (its script never gets to its next line); with
#      OOMPolicy=continue it lives on. What systemd leaves (`systemctl show`, the journal)
#      is what the DEPLOY VERDICT's dv_unit_oom reads.

set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEPLOY_SH="${REPO_ROOT}/scripts/deploy.sh"
E2E_PYTHON="${E2E_PYTHON:?E2E_PYTHON must point at a python with pytest}"
WORK=/var/tmp/phase1-oom-e2e   # kept for the job's diagnostics on failure
UNIT=vpn-bot-deploy-e2e

step() { printf '\n=== %s\n' "$*"; }
fail() { printf 'E2E FAILURE: %s\n' "$*" >&2; exit 1; }
expect() {   # expect <file> <fixed string>
  grep -qF -- "$2" "$1" || { echo "--- $1"; cat "$1"; fail "${1##*/} lacks: $2"; }
}
expect_not() {
  ! grep -qF -- "$2" "$1" || { echo "--- $1"; cat "$1"; fail "${1##*/} has: $2"; }
}
leftover_scopes() { systemctl list-units --all --plain --no-legend 'vpn-bot-deploy-tests-*' 2>/dev/null || true; }
expect_no_leftover_scope() {
  local left
  left="$(leftover_scopes)"
  [[ -z "$left" ]] || fail "a test scope was left behind: ${left}"
}

[[ "${EUID}" -eq 0 ]] || fail "run as root"
rm -rf "$WORK"
install -d -m 0755 "$WORK" "${WORK}/venv/bin"
printf '#!/bin/sh\nexec "%s" "$@"\n' "$E2E_PYTHON" > "${WORK}/venv/bin/python"
chmod 0755 "${WORK}/venv/bin/python"

# project <name> — a tiny pytest project from stdin (tests/test_m.py), in ${WORK}/<name>
project() {
  install -d -m 0755 "${WORK}/$1/wt/tests"
  printf '[pytest]\ntestpaths = tests\n' > "${WORK}/$1/wt/pytest.ini"
  cat > "${WORK}/$1/wt/tests/test_m.py"
  : > "${WORK}/$1/notes"
  chmod 0666 "${WORK}/$1/notes"
}

# driver <name>: run_checkout_tests' own lines, with deploy.sh's functions, the real cgroup
driver() {
  cat > "${WORK}/$1/driver.sh" <<EOF
set -euo pipefail
export DEPLOY_SELFTEST=1 PHASE1_CGROUP_ROOT=/sys/fs/cgroup PHASE1_PROC_CGROUP=/proc/self/cgroup
export E2E_NOTES="${WORK}/$1/notes"
source "${DEPLOY_SH}"
VENV=/nonexistent; VENV_PREV=/nonexistent; STAGE=""
WT="${WORK}/$1/wt"; TEST_VENV="${WORK}/venv"; DEPLOY_TARGET_LABEL="e2e"
step tests
DEPLOY_FAIL_REASON=tests
phase1_collect_total
total="\$PHASE1_TOTAL"
[[ -z "\$total" ]] || printf '[deploy:tests total=%s]\n' "\$total"
phase1_pytest "\$total"
echo "REPORT: \$(phase1_mem_report_line)"
WT=""
deploy_result_ok
EOF
}

# deploy <name> [NAME=value ...]: the driver in a transient service, as redeploy.sh starts
# vpn-bot-deploy (--wait --pipe, OOMPolicy=continue); its output in ${WORK}/<name>.out,
# its exit code in DEPLOY_RC.
DEPLOY_RC=0
deploy() {
  local name="$1"
  shift
  DEPLOY_RC=0
  systemd-run --unit="$UNIT" --collect --wait --pipe --quiet -p OOMPolicy=continue \
    env "$@" bash "${WORK}/${name}/driver.sh" > "${WORK}/${name}.out" 2>&1 < /dev/null || DEPLOY_RC=$?
  echo "--- ${name}: exit ${DEPLOY_RC}"
  cat "${WORK}/${name}.out"
}

# The bot's reading of a run: the DEPLOY VERDICT (the relay agent's copy), then
# services/deploy_result.py — reason, step and what it says of the memory limit.
bot_reading() {
  (cd "$REPO_ROOT" && "$E2E_PYTHON" - "$1" "$2" <<'EOF'
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

from services.deploy_result import deploy_failure_from

loader = SourceFileLoader("agent", "scripts/vpn-relay-agent")
spec = spec_from_loader(loader.name, loader)
agent = module_from_spec(spec)
loader.exec_module(agent)
out = open(sys.argv[1], encoding="utf-8", errors="replace").read()
failure = deploy_failure_from(agent.deploy_verdict(out, int(sys.argv[2])))
stop = failure.memory_stop
print(f"reason={failure.reason} step={failure.step}")
if stop is not None:
    print(f"test={stop.test_no} total={stop.total} nodeid={stop.nodeid} max={stop.memory_max} "
          f"swap={stop.swap_max} peak={stop.peak_mib} collecting={stop.collecting}")
EOF
  )
}

# Kernel lines since <epoch>: the OOM killer's verdicts.
kernel_oom_lines() { journalctl -k --since "@$1" --no-pager -o cat 2>/dev/null | grep -E 'oom-kill:|Out of memory' || true; }

step "0. The host"
systemctl --version | head -n 1
uname -r
echo "cgroup.controllers: $(cat /sys/fs/cgroup/cgroup.controllers)"
swapon --show || true
free -m
"$E2E_PYTHON" -m pytest --version
# Production's stand-in: it must never be touched by what follows.
systemd-run --unit=e2e-canary --collect --quiet sleep infinity
systemctl is-active --quiet e2e-canary.service || fail "the canary did not start"

# --------------------------------------------------------------------------- #
step "1. A healthy run: a scope of its own, the limit, oom_score_adj 1000"
project healthy <<'EOF'
import os

def test_where():
    cg = open("/proc/self/cgroup", encoding="utf-8").read().split("::", 1)[1].strip()
    with open(os.environ["E2E_NOTES"], "a", encoding="utf-8") as fh:
        fh.write(f"cgroup={cg}\n")
        fh.write("adj=" + open("/proc/self/oom_score_adj", encoding="utf-8").read().strip() + "\n")
        fh.write("max=" + open(f"/sys/fs/cgroup{cg}/memory.max", encoding="utf-8").read().strip() + "\n")
        fh.write("swap=" + open(f"/sys/fs/cgroup{cg}/memory.swap.max", encoding="utf-8").read().strip() + "\n")

def test_two():
    pass
EOF
driver healthy
deploy healthy
[[ "$DEPLOY_RC" -eq 0 ]] || fail "the healthy run failed (exit ${DEPLOY_RC})"
out="${WORK}/healthy.out"
notes="${WORK}/healthy/notes"
cat "$notes"
expect "$out" "tests: pytest runs in a scope of its own — MemoryMax=640M MemorySwapMax=512M OOMPolicy=continue BindsTo=${UNIT}.service, oom_score_adj 1000 (probe: memory.max=671088640 memory.swap.max=536870912)"
expect "$out" "[deploy:tests total=2]"
expect "$out" "REPORT: tests memory      : limited — MemoryMax=640M MemorySwapMax=512M"
expect "$out" "[deploy:result ok]"
expect_not "$out" "tests_unlimited"
grep -qE '^cgroup=/.*/vpn-bot-deploy-tests-[0-9]+-[0-9]+-[0-9]+\.scope$' "$notes" || fail "the test did not run in a test scope"
expect "$notes" "adj=1000"
expect "$notes" "max=671088640"
expect "$notes" "swap=536870912"
expect_no_leftover_scope

# --------------------------------------------------------------------------- #
step "2. A test over the limit (256M + 128M swap): killed alone, reason=tests_oom"
project hog <<'EOF'
import os

def note(text):
    with open(os.environ["E2E_NOTES"], "a", encoding="utf-8") as fh:
        fh.write(text + "\n")

def test_a():
    note("ran test_a")

def test_hog():
    note("ran test_hog")
    chunks = []
    for _ in range(48):  # up to 3 GiB, 64 MiB at a time, every page written
        chunks.append(b"\x01" * (64 << 20))
    note("the hog survived")

def test_c():
    note("ran test_c")
EOF
driver hog
t0="$(date +%s)"
deploy hog PHASE1_TEST_MEMORY_MAX=256M PHASE1_TEST_SWAP_MAX=128M
out="${WORK}/hog.out"
notes="${WORK}/hog/notes"
cat "$notes"
[[ "$DEPLOY_RC" -ne 0 ]] || fail "a test over the limit passed"
expect "$out" "[deploy][FAIL] Phase 1 gate: the test that was running (test 2 of 3): tests/test_m.py::test_hog"
expect "$out" "Phase 1 gate: pytest went over its memory limit on e2e at test 2 of 3 — MemoryMax=256M MemorySwapMax=128M, peak "
expect "$out" "killed in its own cgroup (production untouched), no re-run: not a flaky test. Phase 1 stopped, nothing was changed"
expect "$out" "[deploy:result failed step=tests reason=tests_oom]"
expect_not "$out" "running ONLY them"
expect_not "$notes" "the hog survived"
expect_not "$notes" "ran test_c"
[[ "$(grep -c '^ran test_hog$' "$notes")" -eq 1 ]] || fail "the hog ran more than once"
peak="$(sed -nE 's/.*MemorySwapMax=128M, peak ([0-9]+) MiB.*/\1/p' "$out" | head -n 1)"
[[ -n "$peak" ]] || fail "no peak in the message (memory.peak missing on this kernel?)"
echo "peak (memory.peak of the scope): ${peak} MiB"
(( peak >= 200 && peak <= 320 )) || fail "the peak ${peak} MiB is not near MemoryMax=256M"
kernel="$(kernel_oom_lines "$t0")"
printf '%s\n' "$kernel"
grep -qE 'constraint=CONSTRAINT_MEMCG.*oom_memcg=/[^,]*vpn-bot-deploy-tests-[0-9-]+\.scope' <<<"$kernel" \
  || fail "the kernel did not kill inside the test scope (CONSTRAINT_MEMCG)"
! grep -q 'constraint=CONSTRAINT_NONE' <<<"$kernel" || fail "a GLOBAL OOM happened"
systemctl is-active --quiet e2e-canary.service || fail "the canary (production's stand-in) was touched"
expect_no_leftover_scope
bot_reading "$out" "$DEPLOY_RC" | tee "${WORK}/hog.bot"
expect "${WORK}/hog.bot" "reason=tests_oom step=tests"
expect "${WORK}/hog.bot" "test=2 total=3 nodeid=tests/test_m.py::test_hog max=256M swap=128M peak=${peak} collecting=False"

# --------------------------------------------------------------------------- #
step "3. Over the limit while collecting: stopped before the full run"
project collect <<'EOF'
import os

with open(os.environ["E2E_NOTES"], "a", encoding="utf-8") as fh:
    fh.write("collecting\n")
_CHUNKS = [b"\x01" * (64 << 20) for _ in range(48)]

def test_never():
    pass
EOF
driver collect
deploy collect PHASE1_TEST_MEMORY_MAX=256M PHASE1_TEST_SWAP_MAX=128M
out="${WORK}/collect.out"
[[ "$DEPLOY_RC" -ne 0 ]] || fail "a collection over the limit passed"
expect "$out" "Phase 1 gate: pytest went over its memory limit on e2e while collecting the tests — MemoryMax=256M"
expect "$out" "[deploy:result failed step=tests reason=tests_oom]"
[[ "$(grep -c '^collecting$' "${WORK}/collect/notes")" -eq 1 ]] || fail "the full run started after the collection's OOM"
expect_no_leftover_scope

# --------------------------------------------------------------------------- #
step "4. systemctl stop of the deploy unit takes the test scope with it (BindsTo)"
project bind <<'EOF'
import os, time

def test_sleeps():
    with open(os.environ["E2E_NOTES"], "a", encoding="utf-8") as fh:
        fh.write(f"pid={os.getpid()}\n")
    time.sleep(600)
EOF
driver bind
systemd-run --unit="${UNIT}-bind" --collect --quiet -p OOMPolicy=continue bash "${WORK}/bind/driver.sh"
pid=""
for _ in $(seq 1 120); do
  pid="$(sed -n 's/^pid=//p' "${WORK}/bind/notes" | head -n 1)"
  [[ -z "$pid" ]] || break
  sleep 1
done
[[ -n "$pid" ]] || fail "the sleeping test never started"
scope="$(leftover_scopes)"
echo "running: pytest ${pid} in ${scope}"
[[ -n "$scope" ]] || fail "no test scope while the test runs"
systemctl show -p BindsTo "$(awk '{print $1}' <<<"$scope" | head -n 1)"
systemctl stop "${UNIT}-bind.service"
for _ in $(seq 1 30); do
  kill -0 "$pid" 2>/dev/null || break
  sleep 1
done
! kill -0 "$pid" 2>/dev/null || fail "pytest ${pid} outlived the stop of its deploy unit"
expect_no_leftover_scope

# --------------------------------------------------------------------------- #
step "5. OOMPolicy: stop (systemd's default — 2026-12-04) against continue"
hog_then_go_on="\"${E2E_PYTHON}\" -c 'c = [b\"\\x01\" * (64 << 20) for _ in range(48)]'; sleep 5; echo \"SURVIVED rc=\$?\""
for policy in stop continue; do
  t0="$(date +%s)"
  rc=0
  systemd-run --unit="e2e-oompolicy-${policy}" --collect --wait --pipe --quiet \
    -p MemoryMax=192M -p MemorySwapMax=64M -p "OOMPolicy=${policy}" \
    bash -c "$hog_then_go_on" > "${WORK}/oompolicy-${policy}.out" 2>&1 < /dev/null || rc=$?
  echo "--- OOMPolicy=${policy}: systemd-run exit ${rc}"
  cat "${WORK}/oompolicy-${policy}.out"
  systemctl show -p LoadState -p Result "e2e-oompolicy-${policy}.service" > "${WORK}/oompolicy-${policy}.show" || true
  journalctl -u "e2e-oompolicy-${policy}.service" --since "@${t0}" -o cat --no-pager -n 400 \
    > "${WORK}/oompolicy-${policy}.journal" || true
  cat "${WORK}/oompolicy-${policy}.show" "${WORK}/oompolicy-${policy}.journal"
done
expect_not "${WORK}/oompolicy-stop.out" "SURVIVED"
expect "${WORK}/oompolicy-continue.out" "SURVIVED"
# What dv_unit_oom (the DEPLOY VERDICT) makes of systemd's own words, for both units.
(cd "$REPO_ROOT" && "$E2E_PYTHON" - "$WORK" <<'EOF'
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

loader = SourceFileLoader("agent", "scripts/vpn-relay-agent")
spec = spec_from_loader(loader.name, loader)
agent = module_from_spec(spec)
loader.exec_module(agent)
work = sys.argv[1]
for policy in ("stop", "continue"):
    show = open(f"{work}/oompolicy-{policy}.show", encoding="utf-8").read()
    journal = open(f"{work}/oompolicy-{policy}.journal", encoding="utf-8").read()
    print(f"dv_unit_oom[{policy}] = {agent.dv_unit_oom(show, journal)}")
evidence = agent.dv_unit_oom(open(f"{work}/oompolicy-stop.show").read(), open(f"{work}/oompolicy-stop.journal").read())
assert evidence, "dv_unit_oom does not see systemd's oom-kill of the stopped unit"
EOF
) || fail "dv_unit_oom does not read what systemd left of an OOM-killed unit"

systemctl stop e2e-canary.service || true
step "ALL PHASES PASSED"
