#!/usr/bin/env bash
#
# Idempotent, privilege-model-aware production deploy for the VPN Telegram bot.
#
# This script replaces the ad-hoc "paste a command block into an ssh shell"
# redeploy. On the main server it always deploys the current origin/main and is
# fetched FROM origin/main so it deploys itself from tip-of-main. A relay deploys a
# release instead (the newest release tag, or DEPLOY_REF) and hands over to THAT
# revision's deploy.sh, so there too the code that deploys a tree is the tree's own.
#
# The supported entry point is scripts/redeploy.sh, which does exactly this:
#
#   sudo CHECK=1 bash scripts/redeploy.sh    # inspect (PHASE1_ONLY=1), then:
#   sudo bash scripts/redeploy.sh            # deploy
#
# The wrapper fetches origin/main, extracts THIS file from tip-of-main
# (`git show origin/main:scripts/deploy.sh` into /run/vpn-bot-redeploy/deploy.sh) and runs it detached
# under `systemd-run --unit=vpn-bot-deploy` so an ssh disconnect can never strand
# a half-finished deploy. Running that sequence by hand is the no-wrapper fallback.
#
# Invariant: after a run either the new code is running with every assertion
# green, or the system is rolled back to PREV_SHA (code + venv + DB + control-
# plane configs + unit, and every sidecar the deploy restarted is restarted again
# on that code) and the bot is running. The bot is never left stopped. Either way
# the live tree is on local branch `main` (see deploy_branch_phase1); a relay's is
# detached at its target or at PREV_SHA (see relay_resolve_target).
#
# The two supported deployment models are detected, never hardcoded:
#   api-root       XRAY_APPLY_MODE=api, User=root, PRIVILEGE_HELPERS_ENABLED unset
#   helper-nonroot PRIVILEGE_HELPERS_ENABLED=true, User!=root, XRAY_APPLY_MODE!=api
#
# deploy/vpn-bot.service is authoritative and is installed verbatim; the model is
# switched by editing that repo file (guarded by ALLOW_MODEL_SWITCH).
#
# --------------------------------------------------------------------------- #
# HOST ROLE — NODE_ROLE in ${APP_DIR}/.env
# --------------------------------------------------------------------------- #
#   main   (default; also when NODE_ROLE is absent or empty) — the bot server.
#          Everything below this block. Its behaviour does not depend on the role
#          code in any step: the role is resolved and checked before the first
#          mutation, and the main path continues exactly as it always has.
#   relay  an L4 relay (docs/relay.md). Runs NO bot, DB, Xray, AmneziaWG, WARP or
#          Telegram; its .env is the minimal deploy/relay/relay.env.example.
#          The ONE engine that updates a relay: `redeploy.sh` by hand and the relay
#          agent's `update` (scripts/vpn-relay-agent) both end here.
#          Phase 1: fetch origin/main and the tags, pick the target — DEPLOY_REF,
#          default the newest release tag, forward only (relay_resolve_target) — and
#          hand over to the target's own deploy.sh (relay_handover); the same
#          test gate on the target (CI's verdict, else ruff/compileall/pytest),
#          `vpn-relay-apply check --dry-run` from the checkout (the ruleset renders
#          from .env) — no main-only check. Phase 2: backup (live table ip
#          vpnrelay and table inet vpnrelay_input, the relay's helpers, units, sysctl
#          file), detached checkout of the target, install the helpers
#          (OUT_OF_REPO_HELPERS, role relay) and the
#          relay's unit set — every deploy/relay/*.service|*.timer
#          (relay_unit_names, the rule scripts/install.sh and
#          scripts/vpn-bot-host-check use) — verbatim, daemon-reload, enable
#          vpn-relay.service and every timer, reload-or-restart vpn-relay.service
#          (a running relay swaps its tables without a moment of no DNAT), start a
#          timer that is not active (the oneshots a timer runs are never started
#          by hand), verify = `vpn-relay-apply check` and exactly one DNAT per
#          forwarded port in the whole ruleset; any failure rolls back to
#          the backup (files + saved tables + the input filter's dead-man state
#          and confirmation marker) and to the pre-deploy runtime sysctls
#          (ip_forward, conntrack). A TCP set of the input filter that is not
#          confirmed yet is confirmed by main's probe during the restart (DEPLOY
#          OK: "input filter: CONFIRMED by main probe ..."); when main cannot,
#          DEPLOY OK says "input filter: PENDING CONFIRM (reverts at ...)" and why. Its host
#          files (MANAGED_HOST_FILES, role relay) go through the same Phase 1
#          gates and Phase 2 install/rollback as the main server's.
#          See relay_deploy() below.
# Read with env_sed_val (the sed parser of scripts/vpnbot-hy2-warp-mark: quotes,
# spaces, inline comments, `export`, last assignment wins). Any other value is
# refused before anything changes. A role mismatch is refused too: role relay on a
# host where vpn-bot.service or xray.service is active, role main on a host where
# vpn-relay.service is active and vpn-bot.service does not exist.
#
# --------------------------------------------------------------------------- #
# ENVIRONMENT KNOBS
# --------------------------------------------------------------------------- #
# Every knob defaults to the safe value; you opt into risk explicitly. The four
# behaviour knobs below change WHAT the script does. The path knobs further down
# in the Configuration block only relocate files and are covered there.
#
#   PHASE1_ONLY=1
#     What:   Run the ENTIRE read-only Phase 1 (guards, lock, fetch, the test gate
#             — CI's verdict and a smoke, or the whole suite in an isolated
#             worktree —, the migration of a copy of the database, model detection,
#             pre-flight matrix, unit-drift + helper-drift scan, the host-file
#             scan (MANAGED_HOST_FILES + files nothing accounts for), UNIT_SET
#             snapshot, WARP rollback-path facts), print the full report, and
#             exit 0 WITHOUT entering Phase 2 — no `systemctl stop`, no
#             config/unit/venv/helper mutations. Independent of FORCE (runs even
#             when the checkout already matches origin/main).
#     When:   The MANDATORY first step on any new host, and any time you want to
#             inspect what a deploy would do without touching production.
#     Risk:   None — it never mutates. The only "risk" is skipping it and
#             deploying a host you have not vetted.
#
#   FORCE=1
#     What:   Redeploy even when HEAD already equals origin/main (normally that
#             is a no-op exit 0).
#     When:   Re-running a deploy to re-assert unit/helper/config state on a host
#             that is already at tip-of-main (e.g. after a manual change on the
#             box), or to force the helper-drift refresh without a new commit.
#     Risk:   Repeats the full Phase 2 mutation (stop bot, backup, restart) with
#             its brief health-poll data window (see the rollback note below) for
#             no code change. Cheap, but not free — do it in low-traffic windows.
#
#   ALLOW_MODEL_SWITCH=1
#     What:   Permit a deploy whose incoming deploy/vpn-bot.service changes the
#             privilege model (api-root <-> helper-nonroot) relative to the unit
#             installed on the host. Without it, a model mismatch aborts at zero
#             downtime.
#     When:   ONLY after the host itself has already been migrated to the target
#             model (user created, sudoers + helpers installed, .env aligned) and
#             you have verified the target-model preconditions. This script never
#             migrates the host for you.
#     Risk:   Set on an un-migrated host, the bot restarts under a model the host
#             cannot support (wrong user, missing sudoers/helpers) and fails —
#             triggering a rollback. Never a shortcut for the migration itself.
#
#   ALLOW_UNIT_DRIFT=1
#     What:   BYPASSES THE REAL UNIT-DRIFT GATE. deploy.sh installs only
#             vpn-bot.service and the hy2-auth unit (deploy/vpnbot-hy2-auth.service,
#             under HYSTERIA2_AUTH_SERVICE_NAME); when another shipped deploy/*.service
#             differs from the copy installed on the host, that is drift and the
#             deploy stops.
#             This knob continues past it anyway, deploying vpn-bot while leaving
#             the other units stale.
#     When:   Apply ONLY consciously, when the drift is already known and safe —
#             e.g. you have inspected the diff, it is cosmetic or you will apply
#             the units by hand immediately after (the report prints the exact
#             install/restart commands). Never as a reflex to silence the gate.
#     Risk:   You ship new bot code against stale data-plane units. That is
#             exactly the class of failure this gate exists to catch; overriding
#             it blindly can leave a backend running the wrong config.
#             (Out-of-repo HELPER drift is different: Phase 2 now refreshes those
#             helpers itself — see install_out_of_repo_helpers — so it needs no
#             override knob.)
#
#   ALLOW_BACKEND_CONFIG_DRIFT=1
#     What:   BYPASSES THE BACKEND-CONFIG-DRIFT GATE. Phase 1 runs
#             deploy/backend-config-sync.py check, which compares the STRUCTURE of
#             the live Xray, AmneziaWG and Hysteria2 configs against their tracked
#             counterparts (deploy/xray/config.skeleton.json,
#             deploy/awg/awg0.conf.example, deploy/hysteria/config.yaml).
#             Unlike the units, deploy.sh never installs any of these files — the
#             bot itself rewrites the first two at runtime, and the third is
#             installed by deploy/hysteria/install-config.sh by hand — so
#             divergence is reported and the deploy stops. This knob continues
#             past it anyway. (The Hysteria2 half needs PyYAML in the system
#             python3; without it that one backend reports SKIPPED and the other
#             two are still checked.)
#     When:   Apply ONLY consciously: the drift is already known and safe, or you
#             are deploying the very commit that will make the skeleton match and
#             will run `install-xray` by hand right after (the report prints the
#             command). Never as a reflex to silence the gate — and never as a
#             substitute for updating the skeleton when the HOST is the correct
#             side of the diff.
#     Risk:   You ship bot code that assumes one data-plane shape against a host
#             running another. The failure mode is silent: a REALITY inbound whose
#             tag or fallback moved still starts, still accepts the operator's own
#             test client, and only the keys the bot issues stop working.
#             Bot-owned regions (xray clients/shortIds/sendThrough, awg [Peer]
#             blocks) are excluded from the comparison and can never trip this
#             gate, so a finding here is always operator-owned structure.
#
#   ALLOW_SCHEMA_DOWNGRADE=1
#     What:   BYPASSES THE SCHEMA-DOWNGRADE GATE. After start, deploy.sh waits for
#             the live schema_version to reach the value the deployed code targets
#             (CURRENT_SCHEMA_VERSION in db/database.py). A live schema NEWER than
#             that target is a downgrade or a foreign schema and normally triggers
#             a rollback. This knob lets a deliberate downgrade — deploying older
#             code onto a DB a newer build already migrated — proceed anyway.
#     When:   ONLY for a conscious rollback to a prior release whose schema you
#             know is forward-compatible with the newer on-disk data. Never to
#             silence an unexpected "schema newer than code" surprise.
#     Risk:   Older code runs against a newer on-disk schema. Migrations are not
#             reversed, so columns/tables the old code never learned about remain;
#             if it cannot tolerate them it will misbehave or crash. Does NOT relax
#             the "migration did not reach the target" rollback or the hard-fail on
#             an unreadable schema — only the newer-than-target case.
#
#   ALLOW_SSH_CHANGE=1
#     What:   BYPASSES THE SSH GATE of the host files (MANAGED_HOST_FILES, class ssh:
#             sshd_config.d drop-ins and the ssh.socket ListenStream override). When
#             such a file on the host DIFFERS from the repo, Phase 1 shows the diff
#             and the deploy stops before any mutation. With this knob Phase 2
#             installs the repo copy, then sshd -t, daemon-reload + restart
#             ssh.socket (ListenStream) / reload ssh (sshd_config), and requires ssh
#             active and listening on its port(s) — or rolls everything back. An
#             ABSENT ssh file is installed without the knob (nothing to lose), a
#             synced one is never touched.
#     When:   ONLY when the repo copy is the intended one and you have reviewed the
#             diff — and ALWAYS with a second ssh session open to the host until
#             the deploy reports OK. If the HOST is right, copy its file into
#             deploy/host/ssh/ byte-for-byte instead.
#     Risk:   LOCKOUT. A wrong port, a wrong auth setting or a socket that does not
#             come back cuts off every new connection. The port check and the
#             rollback catch a dead port, not a key you can no longer log in with;
#             the open second session is what saves you then.
#     NOT for: /etc/ssh/sshd_config itself (class pristine). That file only ever goes
#             back to the PACKAGE DEFAULT, and only after Phase 1 has proven that
#             `sshd -T` gives byte-for-byte the same effective configuration with it
#             as without it — the proof is the lockout guard there, so the knob is
#             neither needed nor consulted (a deliberate, documented exception).
#     NOT for: the SSH_PORT migration (docs/host-state.md#the-ssh-port). Moving ssh to
#             SSH_PORT changes the two render=ssh-port files without the knob: phase 1
#             only ADDS the new port (the old one keeps listening), phase 2 removes the
#             old one only after a proof that the new one works from outside. The
#             exception covers exactly a host copy that is the rendering of the ports
#             ssh listens on now; a hand edit of those files still needs the knob.
#
#   DRIFT_ACCEPTED=<code>:<hash>[,<code>:<hash>…]   (default: empty)
#     What:   Narrows ALLOW_UNIT_DRIFT=1 and ALLOW_BACKEND_CONFIG_DRIFT=1 to the findings
#             it names (the code and the hash of their [deploy:stop …] lines, "Stops"
#             below): another finding, or one whose file changed since, still stops the
#             deploy. Without one of those knobs it does nothing; empty, they cover
#             everything they are for.
#     When:   The bot's «➡️ Оставить как есть и обновить» sets it to what its screen showed.
#     Risk:   None of its own — it only ever makes a bypass smaller.
#
#   PHASE1_REUSE_STAMP=1
#     What:   Lets a PHASE1_ONLY run rely on the Phase 1 stamp like a real deploy does:
#             the tests of the same commit are not run again within PHASE1_STAMP_TTL,
#             every other gate is.
#     When:   The bot's «⬆️ Обновить бота»: a plan after a finding was fixed.
#     Risk:   As for the stamp itself (docs/deployment.md «The Phase 1 stamp»).
#
#   DEPLOY_REF=<tag|main|sha>   (relay only; default: the newest release tag)
#     What:   The revision a RELAY deploys (docs/relay.md, "Which revision a relay
#             deploys"). Unset: the newest release tag vX.Y[.Z[.W]], by the rule the
#             relay agent's `update` uses (relay_latest_release == the agent's
#             latest_release; tests/test_relay_release_tag.py runs both). `main` =
#             origin/main; a tag name or a commit sha (7-40 hex) = that commit. The
#             tree goes there DETACHED and only FORWARD: a tree already at or ahead of
#             the target is a no-op ("ahead of ..."), one on another line of history
#             is refused before any mutation. The deploy.sh that runs is the target's
#             own (relay_handover).
#     When:   DEPLOY_REF=main to follow main on a relay; a tag to pin a release.
#     Risk:   None beyond a normal deploy: it never moves a relay backwards or
#             sideways. On the main server only empty or `main` is accepted — main
#             always deploys origin/main on local main; anything else stops before
#             any mutation.
#
#   ROLLBACK_ARCHIVE=backup-<tag>-<ts>.tar.gz   (main only; docs/version-rollback.md)
#     What:   A VERSION ROLLBACK: back to the revision a deploy backup of BACKUP_DIR was
#             taken FROM (its .meta's prev_sha; an archive older than the .meta: HEAD in
#             the reflog at the archive's time). No fetch, no test gate (the revision
#             ran here), no helper, unit or host file of the checkout is installed. It
#             puts back what rollback() puts back, through the same functions: the tree
#             (on local main), the venv (the target's requirements, the live one kept in
#             .venv.prev for a failure), vpn-bot.service and the hy2-auth unit from the
#             archive and — ONLY when the target's CURRENT_SCHEMA_VERSION is below the
#             live schema_version — the DB with the files that mirror it (.env, the Xray
#             and AWG configs, the MTProxy dir). An equal schema keeps the live DB: no
#             record is lost. Then the deploy's own start, health poll, schema gate,
#             sidecar restart and log scan. Any failure is rollback(): back to the
#             version that ran, from the backup this run took first.
#             With PHASE1_ONLY=1 it prints the plan (ROLLBACK PLAN) and changes nothing.
#     When:   The wizard's «↩️ Откатить версию» (scripts/wizard/vpn-bot-wizard-rollback),
#             or by hand: sudo ROLLBACK_ARCHIVE=<name> bash scripts/redeploy.sh
#             (redeploy.sh then runs THIS file of HEAD — no fetch).
#     Risk:   A lower schema: every record written after the backup's time is gone (the
#             plan names that time). Host files and /usr/local/sbin helpers stay at the
#             current version (as after rollback()); the next deploy re-syncs them.
#
#   ROLLBACK_LIST=1   (main only)
#     What:   Read-only: one `[rollback:backup ...]` line per deploy backup (newest first)
#             with the revision it holds, its time, the schemas and whether
#             ROLLBACK_ARCHIVE may take it — the wizard's list. Takes no lock.
#
#   DEPLOY_ROLLBACK=1   (relay only; with DEPLOY_REF=<release tag>)
#     What:   The relay's way back to an OLDER release (docs/relay.md «Откат релиза»):
#             the target must be an ANCESTOR of the checkout (the forward-only rule
#             inverted, sideways still refused), the hand-over is skipped (an older
#             deploy.sh never goes backwards — this one deploys the older tree from its
#             files) and the relay's host files stay as they are. The rest is the relay
#             deploy: its tests, backup, helpers and units of the target, verify, and
#             relay_rollback() on a failure. The relay agent's `rollback` sets it.
#
#   PHASE1_TEST_MEMORY_MAX=<size>   (default: 640M)
#   PHASE1_TEST_SWAP_MAX=<size>     (default: 512M)
#     What:   The memory limit of Phase 1's pytest (docs/deployment.md «The memory
#             limit of the Phase 1 tests»): every pytest of Phase 1 runs in a
#             transient systemd scope of its own with MemoryMax= / MemorySwapMax= set
#             to these (a number of bytes, or with K/M/G/T: systemd's base-1024 sizes)
#             and oom_score_adj 1000. A pytest that goes over is killed alone, in its
#             own cgroup — the bot, xray and deploy.sh live on, and the deploy stops
#             with reason=tests_oom (no flaky re-run). Without systemd-run, cgroup v2,
#             its memory controller or swap accounting (memory.swap.max) the tests
#             run as before, unlimited, with [deploy:warn tests_unlimited].
#     When:   Only if a justified growth of the suite needs more (raise the CI budget,
#             PYTEST_RSS_BUDGET_MB in the Makefile, first — it must stay below this).
#     Risk:   The defaults leave production its ~1.2 GB of the host's ~3 GB (961 MiB
#             RAM + 2 GB swap); raising them gives that margin back to the tests.
#
#   DB_OWNER_USER=<user>   (default: vpn-bot)
#     What:   The user that must own the data dir, vpn.db and its -wal/-shm
#             sidecars — i.e. the user the non-root readers (vpnbot-hy2-auth,
#             vpn-bot-subscription) run as. Used by the post-deploy and
#             post-restore ownership assertions and by the rollback's
#             fix_db_perms. Not a privilege-model knob: it names the OWNER of the
#             DB file, never who runs the bot.
#     When:   Only if the readers run as some other user on this host.
#     Risk:   Pointing it at a user the readers do not run as makes the assertion
#             pass while the readers still cannot open the WAL sidecars.
#
#   DEPLOY_SELFTEST=1
#     What:   Test seam only. Sources every function definition then returns
#             before Phase 1, so the pytest harness can drive individual
#             functions with stubbed systemctl/awg/ip/install. NEVER set in
#             production — it would turn a real deploy into a no-op.

set -euo pipefail

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
APP_DIR="${APP_DIR:-/opt/vpn-service}"
DB_PATH="${DB_PATH:-${APP_DIR}/data/vpn.db}"
VENV="${VENV:-${APP_DIR}/.venv}"
VENV_PREV="${VENV_PREV:-${APP_DIR}/.venv.prev}"   # same FS as $VENV so mv is atomic
SYSTEM_UNIT="${SYSTEM_UNIT:-/etc/systemd/system/vpn-bot.service}"
SUDOERS_FILE="${SUDOERS_FILE:-/etc/sudoers.d/vpn-bot}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/vpn-bot}"
TEST_VENV="${TEST_VENV:-/var/lib/vpn-bot-deploy/.venv-test}"
LOCK="${LOCK:-/run/vpn-bot-deploy.lock}"
BACKUP_KEEP="${BACKUP_KEEP:-10}"
ALLOW_MODEL_SWITCH="${ALLOW_MODEL_SWITCH:-0}"
ALLOW_UNIT_DRIFT="${ALLOW_UNIT_DRIFT:-0}"
ALLOW_BACKEND_CONFIG_DRIFT="${ALLOW_BACKEND_CONFIG_DRIFT:-0}"
ALLOW_SCHEMA_DOWNGRADE="${ALLOW_SCHEMA_DOWNGRADE:-0}"
FORCE="${FORCE:-0}"
PHASE1_ONLY="${PHASE1_ONLY:-0}"   # 1 = run all of Phase 1, print report, exit 0 (no mutations)
# The version rollback (main) and its list, the relay's way back (see the knobs above).
ROLLBACK_ARCHIVE="${ROLLBACK_ARCHIVE:-}"
ROLLBACK_LIST="${ROLLBACK_LIST:-0}"
DEPLOY_ROLLBACK="${DEPLOY_ROLLBACK:-0}"
# The Phase 1 stamp (run_checkout_tests, docs/deployment.md «The Phase 1 stamp»): a
# PHASE1_ONLY run whose test gate passed writes it; a real deploy of the same commit,
# constraints, python and role within PHASE1_STAMP_TTL seconds skips the gate — and so does
# a PHASE1_ONLY run with PHASE1_REUSE_STAMP=1. FORCE_TESTS=1 asks neither the stamp nor CI
# and always runs the whole suite here.
# Test fence: under DEPLOY_SELFTEST=1 an unset path never exists (the suite runs as
# root on the host, next to the real stamp); a suite sets its own.
FORCE_TESTS="${FORCE_TESTS:-0}"
PHASE1_REUSE_STAMP="${PHASE1_REUSE_STAMP:-0}"
case "${DEPLOY_SELFTEST:-0}" in
  1) PHASE1_STAMP="${PHASE1_STAMP:-/nonexistent/vpn-bot-selftest/phase1-ok}" ;;
  *) PHASE1_STAMP="${PHASE1_STAMP:-/var/lib/vpn-bot-deploy/phase1-ok}" ;;
esac
PHASE1_STAMP_TTL="${PHASE1_STAMP_TTL:-7200}"
# The memory limit of Phase 1's pytest (phase1_limited; see the ENVIRONMENT KNOBS block
# and «Phase 1's pytest in a cgroup of its own» below for the numbers).
PHASE1_TEST_MEMORY_MAX="${PHASE1_TEST_MEMORY_MAX:-640M}"
PHASE1_TEST_SWAP_MAX="${PHASE1_TEST_SWAP_MAX:-512M}"
# Where the probe and the scope's reader look: the real cgroup v2 tree and this process's
# place in it. Test fence: under DEPLOY_SELFTEST=1 an unset value never exists (the suite
# runs as root on the host), so a suite sees no cgroup unless it builds one; outside the
# selftest both are fixed.
case "${DEPLOY_SELFTEST:-0}" in
  1) PHASE1_CGROUP_ROOT="${PHASE1_CGROUP_ROOT:-/nonexistent/vpn-bot-selftest/cgroup}"
     PHASE1_PROC_CGROUP="${PHASE1_PROC_CGROUP:-/nonexistent/vpn-bot-selftest/proc-self-cgroup}" ;;
  *) PHASE1_CGROUP_ROOT=/sys/fs/cgroup
     PHASE1_PROC_CGROUP=/proc/self/cgroup ;;
esac
# Where db_migration_phase1 keeps the copy of the live database it migrates: a directory of
# its own per run, 0700, gone at the end of it. The same fence.
case "${DEPLOY_SELFTEST:-0}" in
  1) DB_CHECK_ROOT="${DB_CHECK_ROOT:-/nonexistent/vpn-bot-selftest/db-check}" ;;
  *) DB_CHECK_ROOT=/var/lib/vpn-bot-deploy ;;
esac

ENV_FILE="${ENV_FILE:-${APP_DIR}/.env}"
XRAY_CONF="${XRAY_CONF:-/usr/local/etc/xray/config.json}"
AWG_CONF="${AWG_CONF:-/etc/amnezia/amneziawg/awg0.conf}"
HYSTERIA_CONF="${HYSTERIA_CONF:-/etc/hysteria/config.yaml}"
MTPROXY_DIR="${MTPROXY_DIR:-/etc/mtproxy}"
# MTProxy managed drop-in: the directory is derived from ${MTPROTO_SERVICE_NAME}
# and BOTH filename spellings (vpn-bot-managed.conf, legacy vpnbot-managed.conf)
# are probed at use — see resolve_mtproxy_dropin(). Never hardcode a single path.

XRAY_UNIT="${XRAY_UNIT:-xray.service}"   # re-derived from ${XRAY_SERVICE_NAME} once .env is read
AWG_UNIT="${AWG_UNIT:-awg-quick@awg0.service}"
WARP_IFACE="${WARP_IFACE:-out-warp}"
# WARP source selectors to verify. The host carries more than one `ip rule`
# (the AWG client subnet AND the Hysteria2 source address), so this is a list.
# Override with a space-separated WARP_SRCS env value. Without one, the client subnet
# is AWG_NETWORK of .env (resolve_warp_srcs, once .env is read) — the subnet
# scripts/vpn-bot-warp-routes diverts (awg0's connected route) — not a literal.
WARP_SRCS_OVERRIDE="${WARP_SRCS:-}"
WARP_CLIENT_SUBNET_DEFAULT="10.0.0.0/24"   # == config/settings.py AWG_NETWORK default
WARP_PROXY_SRC_DEFAULT="172.16.0.2"        # == scripts/vpn-bot-warp-split PROXY_SRC default
read -r -a WARP_SRCS <<< "${WARP_SRCS:-${WARP_CLIENT_SUBNET_DEFAULT} ${WARP_PROXY_SRC_DEFAULT}}"
# WARP data-plane oneshots to reapply after an AWG restart, in dependency order
# (per each unit's After=/Requires=, NOT alphabetical). Host-verify the names.
WARP_ONESHOTS=(warp-routes.service vpn-bot-warp-split.service vpnbot-hy2-warp-mark.service warp-failsafe.service)

# Protocols removed from this host by deploy/helpers/vpn-bot-protocol-uninstall — one
# marker file per protocol (docs/protocol-uninstall.md). A marker takes the protocol's
# units, host files and helpers out of EVERY check below: UNIT_SET and its post-state
# regression, the unit drift scan, the protocol report, the MANAGED_HOST_FILES gates,
# OUT_OF_REPO_HELPERS and the WARP_ONESHOTS reapply. Without it the next deploy would
# watch units that are gone on purpose — Xray has no *_ENABLED flag at all — and
# reinstall the danted drop-in for a purged dante-server. Overridable for the
# DEPLOY_SELFTEST suites only.
# Test fence. deploy.sh runs the pytest suite AS ROOT on the production host in
# Phase 1, where real markers live, so under DEPLOY_SELFTEST=1 an unset value points
# at a directory that never exists: a suite that sources this file sees no removed
# protocol unless it sets UNINSTALL_MARKER_DIR itself, and an explicit value is kept.
# Without this a host marker for mtproto gates a test's own mtproxy drop-in off. The
# Python side is fenced the same way (tests/conftest.py). Outside the selftest the
# default is the real directory, as before. A `case`, not `if [[ ... == "1" ]]`:
# that exact line marks the DEPLOY_SELFTEST seam below for the tests.
case "${DEPLOY_SELFTEST:-0}" in
  1) UNINSTALL_MARKER_DIR="${UNINSTALL_MARKER_DIR:-/nonexistent/vpn-bot-selftest/uninstalled}" ;;
  *) UNINSTALL_MARKER_DIR="${UNINSTALL_MARKER_DIR:-/etc/vpn-bot/uninstalled}" ;;
esac
UNINSTALL_PROTOCOLS=(xray awg socks5 mtproto hysteria2)

# git fetch (deploy_git_fetch): tried DEPLOY_FETCH_TRIES times in all while its error is the
# network's, DEPLOY_FETCH_PAUSE x the attempt seconds apart; any other error is final. A
# failure is then named by THE network check (scripts/vpn-relay-netcheck: dns | egress, docs/
# relay.md «When the relay's network is broken»): the installed helper on a relay, else the
# checkout's copy (the main server). Test fence: under DEPLOY_SELFTEST=1 an unset helper never
# exists (a suite sets its own stub).
DEPLOY_FETCH_TRIES="${DEPLOY_FETCH_TRIES:-3}"
DEPLOY_FETCH_PAUSE="${DEPLOY_FETCH_PAUSE:-5}"
DEPLOY_FETCH_NETWORK_RE='Could not resolve host|Temporary failure in name resolution|Failed to connect|Connection timed out|Connection refused|Connection reset|Operation timed out|Network is unreachable|No route to host|early EOF|RPC failed|The remote end hung up unexpectedly|gnutls_handshake|SSL_connect|TLS connection'
case "${DEPLOY_SELFTEST:-0}" in
  1) DEPLOY_NETCHECK="${DEPLOY_NETCHECK:-/nonexistent/vpn-bot-selftest/vpn-relay-netcheck}" ;;
  *) DEPLOY_NETCHECK="${DEPLOY_NETCHECK:-}" ;;
esac

# systemd-networkd drop-in that keeps networkd from flushing the WARP `ip rule`s it
# did not create (ManageForeignRoutingPolicyRules/Routes=no). Tracked at
# deploy/networkd/10-keep-foreign-rules.conf; the Phase 1 check below is
# informational (never fatal) — WARP is modular, so its absence is not an error.
NETWORKD_DROPIN_SRC="${NETWORKD_DROPIN_SRC:-deploy/networkd/10-keep-foreign-rules.conf}"
NETWORKD_DROPIN_DST="${NETWORKD_DROPIN_DST:-/etc/systemd/networkd.conf.d/10-keep-foreign-rules.conf}"

# All-in-one subscription endpoint. Shipped as deploy/vpn-bot-subscription.service,
# so UNIT_SET picks it up automatically (source (c) in assemble_unit_set) and
# deploy.sh reports it as drift instead of installing it — same treatment as every
# non-bot unit. The Phase 1 check below is informational only: the endpoint is
# gated by SUBSCRIPTION_ENABLED and a host that has not deployed it is normal.
SUBSCRIPTION_UNIT="${SUBSCRIPTION_UNIT:-vpn-bot-subscription.service}"
# How long the Phase 1 port check keeps re-testing a port that is not listening
# yet, while the unit is ACTIVE. The endpoint takes a few seconds from start to bind (it
# imports services.xray + bot.formatters before binding — see the unit header and
# docs/subscription.md; ~20s up to v3.11.2, and a rollback goes there), so a deploy that lands inside that window would otherwise
# print a false "NOT listening" for a perfectly healthy service. Only ever costs
# wall-clock on the path that was about to warn; the check stays never-fatal.
SUBSCRIPTION_BIND_WAIT="${SUBSCRIPTION_BIND_WAIT:-30}"
# How long Phase 2 keeps re-testing the hy2-auth loopback port (HYSTERIA2_AUTH_LISTEN)
# after restarting that sidecar, once a second. The unit is Type=simple: it reads
# `active` the moment the process is exec'd and binds ~2s later, so the single check
# this replaced warned "NOT listening" on every deploy since PR #282 while `ss` showed
# the port held two seconds on. Informational only, like SUBSCRIPTION_BIND_WAIT;
# 0 = one check, no retry. A value that is not a whole number of seconds warns and
# falls back to 20 (checked once the output helpers exist, below).
HY2_AUTH_BIND_TIMEOUT="${HY2_AUTH_BIND_TIMEOUT:-20}"
# How long Phase 2 waits for a sidecar unit it just restarted to read back as
# `active` before calling it a regression. NOT a port/bind wait — the start-to-bind
# window has exactly one implementation (wait_for_listen, used by both sidecar port
# checks) and this is not it. This only absorbs the moment a just-restarted
# Type=simple unit spends in `activating`, so a healthy restart is never misread as
# a failure.
SIDECAR_ACTIVE_WAIT="${SIDECAR_ACTIVE_WAIT:-20}"

# Relay role (NODE_ROLE=relay, see the HOST ROLE block in the header). None of
# these is read on a main server.
NODE_ROLE=""                                   # resolved by resolve_node_role: main | relay
RELAY_UNIT="vpn-relay.service"
RELAY_UNIT_SRC="deploy/relay/vpn-relay.service"   # checkout-relative; installed verbatim
RELAY_SYSTEM_UNIT="${RELAY_SYSTEM_UNIT:-/etc/systemd/system/vpn-relay.service}"
# The relay's whole unit set: every deploy/relay/*.service|*.timer of the checkout
# Phase 2 installs (relay_unit_names — the same rule as scripts/install.sh and
# scripts/vpn-bot-host-check), each installed verbatim next to RELAY_SYSTEM_UNIT
# (relay_unit_dst). vpn-relay.service is one of them. Filled by relay_snapshot_prestate.
declare -a RELAY_UNITS=()
declare -A RELAY_UNIT_STATES=()       # unit -> absent | synced | legacy | differs (relay_unit_state)
declare -A RELAY_PRE_UNIT_FILE=()     # unit -> present | absent: its unit file before the deploy
declare -A RELAY_PRE_UNIT_ACTIVE=()   # unit -> is-active before the deploy
declare -A RELAY_PRE_UNIT_ENABLED=()  # unit -> is-enabled before the deploy
RELAY_HELPER="/usr/local/sbin/vpn-relay-apply"     # == its OUT_OF_REPO_HELPERS destination
RELAY_SYSCTL_FILE="${RELAY_SYSCTL_FILE:-/etc/sysctl.d/90-vpn-relay.conf}"
# The hand-installed relay loaded this file; after the first successful deploy it
# is renamed to ${RELAY_LEGACY_NFT}.pre-repo.<ts> (never deleted) and not read again.
RELAY_LEGACY_NFT="${RELAY_LEGACY_NFT:-/etc/vpn-relay.nft}"
RELAY_TABLE="vpnrelay"
# Where the pre-deploy `nft list table ip vpnrelay` dump sits INSIDE the backup
# stage/archive (the relay rollback restores from the stage, never by extracting
# an archive into /).
RELAY_TABLE_DUMP="/var/lib/vpn-bot-deploy/relay-table.pre-deploy.nft"
# The input filter vpn-relay-apply owns (table inet vpnrelay_input), its dump in the
# stage, the dead-man timer that guards an unconfirmed filter and the helper's note
# of the set waiting for input-confirm — the SAME names/paths as in
# scripts/vpn-relay-apply (tests/test_relay_deploy.py pins them together).
RELAY_INPUT_TABLE="vpnrelay_input"
RELAY_INPUT_DUMP="/var/lib/vpn-bot-deploy/relay-input-table.pre-deploy.nft"
RELAY_DEADMAN_TIMER="vpn-relay-input-deadman.timer"
RELAY_INPUT_PENDING="${RELAY_INPUT_PENDING:-/run/vpn-relay/input.pending}"
# The confirmed set (written by input-confirm or by main's probe during the restart:
# backed up and restored with the rest) and the probe's note for that set.
RELAY_INPUT_MARKER="${RELAY_INPUT_MARKER:-/etc/vpn-relay/input.confirmed}"
RELAY_INPUT_PROBE="${RELAY_INPUT_PROBE:-/run/vpn-relay/input.probe}"
# Phase 1 pre-state of the relay, the rollback's reference.
RELAY_PRE_ACTIVE=""
RELAY_PRE_ENABLED=""
RELAY_PRE_FORWARD=""
RELAY_PRE_TABLE=""
RELAY_PRE_INPUT_TABLE=""   # present | absent
RELAY_PRE_DEADMAN=""       # the dead-man timer's ActiveState before the deploy
# vpn-relay-apply apply sets these from the relay's .env (RELAY_CONNTRACK_*); the
# rollback puts back the runtime values they had before the deploy.
RELAY_CT_MAX_KEY="net.netfilter.nf_conntrack_max"
RELAY_CT_EST_KEY="net.netfilter.nf_conntrack_tcp_timeout_established"
RELAY_PRE_CT_MAX=""      # empty = unreadable before the deploy (nf_conntrack not loaded)
RELAY_PRE_CT_EST=""
RELAY_UNIT_STATE=""      # absent | synced | legacy | differs (relay_unit_state)
RELAY_RENDER_OUT=""
RELAY_LIVE_OUT=""
RELAY_LIVE_RC=""

# Out-of-repo privileged helpers: tracked SOURCE lives in the checkout, the
# INSTALLED copy lives under /usr/local/sbin. Advancing the checkout (Phase 2's
# `git checkout -f -B main origin/main`, formerly `git reset --hard origin/main`)
# advances the source but NEVER the installed copy, so a fixed helper would keep
# running stale — which is exactly how a broken vpn-bot-warp-routes survived a
# source fix and took warp-routes.service down (deploy/helpers/README.md L101-106).
# Phase 2 (install_out_of_repo_helpers) now closes that drift: it reinstalls any
# helper whose installed copy differs from the checkout. Managed here are the WARP
# full-tunnel helpers (the ones the WARP deploy presupposes, README L94-99, with no
# other install step), the WARP split-routing layer + the boot failsafe (installed
# from scripts/ by deploy/setup-nonroot-helper-mode.sh L82-92), vpnbot-hy2-warp-mark
# (the Hysteria2 -> WARP fwmark tagger, previously hand-maintained on the box) and
# vpn-bot-db-perms (the vpn.db ownership helper vpn-bot.service runs as
# ExecStartPre); the backend helpers under deploy/helpers/ (helper-nonroot mode:
# deploy/setup-nonroot-helper-mode.sh installs them once, every deploy keeps them
# current — Z08-023) and the MTProxy managed-mode wrapper (deploy/run-mtproxy-managed,
# whose host copy is /opt/vpn-service/scripts/run-mtproxy-managed).
#
# THIS LIST MUST COVER EVERY scripts/ FILE THAT IS INSTALLED TO /usr/local/sbin.
# A helper that is installed on the host but missing here is invisible to the
# drift gate, which then reports "no drift to close" while the installed copy
# stays stale — a green report on an unclosed drift, worse than no gate at all.
# That is not hypothetical: PR #274 changed scripts/vpn-bot-warp-split, the deploy
# reported green, and the installed copy never moved (2026-08-01) — the three split
# helpers, and warp-failsafe with them, were simply absent from this array.
# Registration completeness is now pinned by
# tests/test_deploy_helper_registry_guard.py, which fails CI when a scripts/ helper
# is installed to /usr/local/sbin without an entry here — and, from the other end,
# when a shipped deploy/*.service or deploy/*.timer EXECUTES a /usr/local/sbin path
# (Exec*=), or a deploy/sudoers.d/* fragment grants one, that has no entry here.
# That second scan is anchored at the install site, so it still fires for a helper
# whose source is not (or is no longer) a scripts/ file.
# Format per entry:
#   "<checkout-relative-source>|<installed-absolute-path>[|<policy>[|<role>[|<absent-reason>[|<mode>]]]]"
# mode (default 0755): the mode an install gives the copy (root:root always).
# policy (default absent-ok when the field is omitted):
#   absent-ok  an ABSENT installed copy means the piece it belongs to is not on this
#              host (WARP not deployed; the relay agent before pairing), so installing
#              the helper alone would be pointless — absent is not drift and is never
#              "fixed". <absent-reason> says WHY for this entry; Phase 2 prints it on
#              its "leaving absent" line (helper_absent_reason) — every absent-ok
#              entry carries one (tests/test_deploy_helper_registry_guard.py).
#   required   the helper MUST exist on every host because a systemd unit names it
#              in Exec*=; absent is installed, not tolerated. Without this,
#              vpn-bot.service's ExecStartPre would fail 203/EXEC on a clean host.
# role (default main when the field is omitted): the host role (NODE_ROLE) the
# entry belongs to. scan_out_of_repo_helpers only ever sees the entries of the
# host's own role, so a main server never scans, installs or reports a relay
# helper and a relay never touches the WARP/DB helpers. `required` means
# "required on every host OF THAT ROLE". An entry with an <absent-reason> spells its
# role out (the fields are positional).
OUT_OF_REPO_HELPERS=(
  "scripts/vpn-bot-warp-install|/usr/local/sbin/vpn-bot-warp-install|absent-ok|main|WARP not deployed here"
  "scripts/vpn-bot-warp-iface|/usr/local/sbin/vpn-bot-warp-iface|absent-ok|main|WARP not deployed here"
  "scripts/vpn-bot-warp-routes|/usr/local/sbin/vpn-bot-warp-routes|absent-ok|main|WARP not deployed here"
  "scripts/vpn-bot-warp-status|/usr/local/sbin/vpn-bot-warp-status|absent-ok|main|WARP not deployed here"
  # WARP selective-split layer + the boot failsafe. Additive on top of the
  # full-tunnel base, installed unconditionally by setup-nonroot-helper-mode.sh
  # but never auto-enabled, so absent-ok is the right policy for all four.
  "scripts/vpn-bot-warp-split|/usr/local/sbin/vpn-bot-warp-split|absent-ok|main|WARP not deployed here"
  "scripts/vpn-bot-warp-split-state|/usr/local/sbin/vpn-bot-warp-split-state|absent-ok|main|WARP not deployed here"
  "scripts/vpn-bot-warp-split-apply|/usr/local/sbin/vpn-bot-warp-split-apply|absent-ok|main|WARP not deployed here"
  "scripts/warp-failsafe|/usr/local/sbin/warp-failsafe|absent-ok|main|WARP not deployed here"
  "scripts/vpnbot-hy2-warp-mark|/usr/local/sbin/vpnbot-hy2-warp-mark|absent-ok|main|WARP not deployed here"
  "scripts/vpn-bot-db-perms|/usr/local/sbin/vpn-bot-db-perms|required"
  # The backend helpers of the helper-nonroot mode (deploy/helpers/README.md). A root-model
  # host has none (the bot runs them from the checkout), so absent-ok; where the mode is set
  # up a redeploy keeps them current instead of a rerun of the setup script (Z08-023).
  "deploy/helpers/vpn-bot-socks5-user|/usr/local/sbin/vpn-bot-socks5-user|absent-ok|main|the helper-nonroot mode is not set up on this host (deploy/setup-nonroot-helper-mode.sh)"
  "deploy/helpers/vpn-bot-xray-apply|/usr/local/sbin/vpn-bot-xray-apply|absent-ok|main|the helper-nonroot mode is not set up on this host (deploy/setup-nonroot-helper-mode.sh)"
  "deploy/helpers/vpn-bot-awg-apply|/usr/local/sbin/vpn-bot-awg-apply|absent-ok|main|the helper-nonroot mode is not set up on this host (deploy/setup-nonroot-helper-mode.sh)"
  "deploy/helpers/vpn-bot-mtproxy-apply|/usr/local/sbin/vpn-bot-mtproxy-apply|absent-ok|main|the helper-nonroot mode is not set up on this host (deploy/setup-nonroot-helper-mode.sh)"
  "deploy/helpers/vpn-bot-protocol-uninstall|/usr/local/sbin/vpn-bot-protocol-uninstall|absent-ok|main|the helper-nonroot mode is not set up on this host (deploy/setup-nonroot-helper-mode.sh)"
  # The MTProxy managed-mode wrapper: mtproxy.service's ExecStart= (the vpn-bot-managed.conf
  # drop-in). Installed where managed mode is set up (docs/proxy.md); a changed copy
  # restarts mtproxy if it was active (install_out_of_repo_helpers). 0700 as the docs set it.
  "deploy/run-mtproxy-managed|/opt/vpn-service/scripts/run-mtproxy-managed|absent-ok|main|MTProxy managed mode is not set up on this host (docs/proxy.md)|0700"
  # L4 relay data plane: executed by deploy/relay/vpn-relay.service (ExecStart=),
  # so `required` on every relay host; invisible on a main server.
  "scripts/vpn-relay-apply|/usr/local/sbin/vpn-relay-apply|required|relay"
  # The relay agent (docs/relay.md#the-agent-vpn-relay-agent): the forced command of the
  # main bot's key, installed by scripts/install.sh --relay only, i.e. when the relay is
  # paired from the bot — a relay deployed by hand, or one not paired yet, has none, so
  # absent-ok; where it is installed a redeploy keeps it current.
  "scripts/vpn-relay-agent|/usr/local/sbin/vpn-relay-agent|absent-ok|relay|installed at pairing from the bot — there is none before pairing"
  # The host invariants check (docs/host-state.md#effective-state): executed by
  # vpn-bot-host-check.service (a MANAGED_HOST_FILES unit of BOTH roles), so
  # `required` on every host of either role — one entry per role.
  "scripts/vpn-bot-host-check|/usr/local/sbin/vpn-bot-host-check|required"
  "scripts/vpn-bot-host-check|/usr/local/sbin/vpn-bot-host-check|required|relay"
  # The SSH port migration (docs/host-state.md#the-ssh-port): executed by
  # vpn-bot-ssh-port.service (a MANAGED_HOST_FILES unit of BOTH roles) and, on main,
  # by the bot through sudo (`confirm`) — `required` on every host of either role.
  "scripts/vpn-bot-ssh-port|/usr/local/sbin/vpn-bot-ssh-port|required"
  "scripts/vpn-bot-ssh-port|/usr/local/sbin/vpn-bot-ssh-port|required|relay"
  # The relay's scheduled reboot (docs/relay.md «Scheduled reboot»): executed by
  # even-day-reboot.service (ExecCondition=, the guard drop-in of MANAGED_HOST_FILES) and
  # by the agent (`reboot-offset-set` renders the timer's drop-in with it) — `required`.
  "scripts/vpn-relay-reboot|/usr/local/sbin/vpn-relay-reboot|required|relay"
  # THE network check (docs/relay.md «When the relay's network is broken»): the agent's
  # `status` (net) and its update's gate run it, deploy.sh names a failed fetch with it —
  # `required` on every relay. The main server runs the checkout's copy (deploy_fetch_reason).
  "scripts/vpn-relay-netcheck|/usr/local/sbin/vpn-relay-netcheck|required|relay"
  # An internal relay's choice of its upstream (docs/failover.md): executed by
  # vpn-relay-failover.service (deploy/relay/) and by the agent (`failover-*`, `probe`,
  # `status`) — `required` on every relay; it does nothing until the bot switches it on.
  "scripts/vpn-relay-failover|/usr/local/sbin/vpn-relay-failover|required|relay"
  # A relay abroad watches the main server (docs/rescue-bot.md): executed by
  # vpn-relay-watch.service (deploy/relay/) and by the agent (`main-watch-*`, `status`) —
  # `required` on every relay; it does nothing until the bot switches it on.
  "scripts/vpn-relay-watch|/usr/local/sbin/vpn-relay-watch|required|relay"
  # THE OS packages engine (docs/packages.md): executed by vpn-pkg-check.service (a
  # MANAGED_HOST_FILES unit of BOTH roles), by the relay agent (`pkg-upgrade` starts its
  # `run` in vpn-pkg-update.service) and loaded by the wizard's `packages` mode on main —
  # `required` on every host of either role.
  "scripts/vpn-pkg-update|/usr/local/sbin/vpn-pkg-update|required"
  "scripts/vpn-pkg-update|/usr/local/sbin/vpn-pkg-update|required|relay"
  # Who installs the security updates, Ubuntu or the bot, and the guard that gives them back to
  # Ubuntu (docs/packages.md): executed by vpn-pkg-security.service (a MANAGED_HOST_FILES unit
  # of BOTH roles), by the relay agent (`pkg-security`) and by the wizard's `packages` mode on
  # main — `required` on every host of either role. Its /etc/apt/apt.conf.d/99vpn-bot-security
  # is the admin's choice, not a repo file: the deploy never writes or removes it.
  "scripts/vpn-pkg-security|/usr/local/sbin/vpn-pkg-security|required"
  "scripts/vpn-pkg-security|/usr/local/sbin/vpn-pkg-security|required|relay"
  # The main server's UFW (docs/host-state.md#the-firewall-ufw): executed by the deploy,
  # by vpn-bot-ufw-deadman.service, by vpn-bot-ssh-port (firewall-open/close) and by
  # the bot through sudo (`apply`, `confirm`) — `required` on main; a relay has no UFW.
  "scripts/vpn-bot-ufw-apply|/usr/local/sbin/vpn-bot-ufw-apply|required"
  # The setup wizard (docs/wizard.md): the bot runs `vpn-bot-wizard launch` through sudo
  # (exact-path grant) or as root; the launcher starts its own `run` in a transient unit,
  # which runs the mode helpers next to it and loads the library next to it — all of
  # them must be on every main host, so `required`. A relay has no bot and no wizard.
  "scripts/wizard/vpn-bot-wizard|/usr/local/sbin/vpn-bot-wizard|required"
  "scripts/wizard/vpn-bot-wizard-lib|/usr/local/sbin/vpn-bot-wizard-lib|required"
  "scripts/wizard/vpn-bot-wizard-selfcheck|/usr/local/sbin/vpn-bot-wizard-selfcheck|required"
  "scripts/wizard/vpn-bot-wizard-dump|/usr/local/sbin/vpn-bot-wizard-dump|required"
  "scripts/wizard/vpn-bot-wizard-update|/usr/local/sbin/vpn-bot-wizard-update|required"
  "scripts/wizard/vpn-bot-wizard-packages|/usr/local/sbin/vpn-bot-wizard-packages|required"
  "scripts/wizard/vpn-bot-wizard-cert|/usr/local/sbin/vpn-bot-wizard-cert|required"
  "scripts/wizard/vpn-bot-wizard-protocol|/usr/local/sbin/vpn-bot-wizard-protocol|required"
  "scripts/wizard/vpn-bot-wizard-site|/usr/local/sbin/vpn-bot-wizard-site|required"
  # «🌐 Смена IP» (docs/ip-change.md): the host's part of an IP change (.env, the WARP
  # anti-loop route; the bot's DNS part through the wizard's asks). Run by the launcher's
  # unit like every mode helper — `required` on main: the drift alert's button is on every
  # main host. A relay has no wizard.
  "scripts/wizard/vpn-bot-wizard-ipchange|/usr/local/sbin/vpn-bot-wizard-ipchange|required"
  # «⚙️ Параметры» (docs/parameters.md): the owner's changes of the catalogued parameters in
  # .env. Run by the launcher's unit like every mode helper — `required` on main: the screen is
  # on every main host. A relay has no wizard.
  "scripts/wizard/vpn-bot-wizard-settings|/usr/local/sbin/vpn-bot-wizard-settings|required"
  "scripts/wizard/vpn-bot-wizard-drift|/usr/local/sbin/vpn-bot-wizard-drift|required"
  "scripts/wizard/vpn-bot-wizard-repair|/usr/local/sbin/vpn-bot-wizard-repair|required"
  "scripts/wizard/vpn-bot-wizard-subscription|/usr/local/sbin/vpn-bot-wizard-subscription|required"
  "scripts/wizard/vpn-bot-wizard-protoback|/usr/local/sbin/vpn-bot-wizard-protoback|required"
  # «🌐 Смена домена» (docs/domain-change.md): the host's part of a domain change (the
  # certificate through vpn-bot-cert, REALITY serverNames, nginx's server_name, .env; the
  # bot's DNS and relays through the wizard's asks). Run by the launcher's unit like every
  # mode helper — `required` on main: the screen is on every main host. A relay has no wizard.
  "scripts/wizard/vpn-bot-wizard-domain|/usr/local/sbin/vpn-bot-wizard-domain|required"
  # «💾 Бэкап и восстановление» (docs/backup-restore.md): the full snapshot's library (THE
  # registry of what a snapshot holds, its format, the layout — loaded by the two helpers
  # below like vpn-bot-wizard-lib), the read-only «backup» mode (the snapshot into the bot's
  # RuntimeDirectory; also the scheduled offsite one) and the «restore» mode. Run by the
  # launcher's unit like every mode helper — `required` on main: a fresh install restores
  # from its first minute. A relay has no wizard.
  "scripts/wizard/vpn-bot-wizard-snapshot|/usr/local/sbin/vpn-bot-wizard-snapshot|required"
  "scripts/wizard/vpn-bot-wizard-backup|/usr/local/sbin/vpn-bot-wizard-backup|required"
  "scripts/wizard/vpn-bot-wizard-restore|/usr/local/sbin/vpn-bot-wizard-restore|required"
  # «↩️ Откатить версию» (docs/version-rollback.md): the list of deploy backups and the run of
  # deploy.sh's ROLLBACK_ARCHIVE; «🔁 Безопасный ребут» (docs/reboot.md): the gate, the delayed
  # reboot and the timer's own `fire`; the report after every boot (`postboot`, read-only).
  # Run by the launcher's unit like every mode helper — `required` on main: the menu offers
  # them on every main host. A relay has no wizard (its rollback is the agent's `rollback`).
  "scripts/wizard/vpn-bot-wizard-rollback|/usr/local/sbin/vpn-bot-wizard-rollback|required"
  "scripts/wizard/vpn-bot-wizard-reboot|/usr/local/sbin/vpn-bot-wizard-reboot|required"
  "scripts/wizard/vpn-bot-wizard-postboot|/usr/local/sbin/vpn-bot-wizard-postboot|required"
  # «🔑 Ротация REALITY» (docs/reality-rotation.md), «🚨 Компрометация» (docs/compromise.md) — it loads
  # the REALITY helper like the lib — and «⬆️ Xray / Hysteria2» (docs/core-update.md). Run by the
  # launcher's unit like every mode helper — `required` on main: the menu offers them on every main
  # host. A relay has no wizard.
  "scripts/wizard/vpn-bot-wizard-reality|/usr/local/sbin/vpn-bot-wizard-reality|required"
  "scripts/wizard/vpn-bot-wizard-compromise|/usr/local/sbin/vpn-bot-wizard-compromise|required"
  "scripts/wizard/vpn-bot-wizard-core|/usr/local/sbin/vpn-bot-wizard-core|required"
  # The domain change's migration counter (docs/domain-change.md): READ-ONLY, the SNI of
  # Xray's XHTTP clients from its error log (/var/log/xray is nobody's 0700 — root reads it);
  # the bot runs it through sudo, exact grant `--json` — `required` on main with its screen.
  "scripts/vpn-bot-domain-stats|/usr/local/sbin/vpn-bot-domain-stats|required"
  # The bot's TLS certificate (docs/certificate.md): the registry of its readers and THE
  # reloadcmd acme.sh calls after a renewal (`vpn-bot-cert deploy`, once the domain is
  # adopted), the `cert` wizard mode's worker and the bot's status (sudo, exact grant
  # `status --json`) — `required` on main: a reloadcmd naming a missing file is a renewal
  # nobody lays out. A relay holds no certificate.
  "scripts/vpn-bot-cert|/usr/local/sbin/vpn-bot-cert|required"
  # Installing a protocol from the bot (docs/protocol-install.md): the worker of the
  # `protocol` wizard mode, the mirror of vpn-bot-protocol-uninstall (whose manifest it
  # keeps symmetric). Run by the mode helper as root inside the wizard's unit — never
  # granted to the bot — and it must be on every main host the wizard may install on, so
  # `required`. A relay installs no protocol.
  "scripts/vpn-bot-protocol-install|/usr/local/sbin/vpn-bot-protocol-install|required"
  # The decoy site behind the REALITY self-steal and the Hysteria2 masquerade (docs/site.md):
  # the worker of the `site` wizard mode (an uploaded archive or a kept version, swapped
  # atomically; nginx's configuration and the certificate only read) and the bot's view of
  # the site (sudo, exact grant `status --json`) — `required` on main: «🌐 Сайт» is on
  # every main host. A relay serves no site.
  "scripts/vpn-bot-site|/usr/local/sbin/vpn-bot-site|required"
  "scripts/vpn-bot-site-events|/usr/local/sbin/vpn-bot-site-events|required"
  # The emergency TOTP reset (docs/wizard.md#emergency-reset): a root CLI for the day the
  # phone AND the backup codes are gone — it has to be on the host BEFORE that day.
  "scripts/vpn-bot-totp-reset|/usr/local/sbin/vpn-bot-totp-reset|required"
  # The rescue bot (docs/rescue-bot.md): executed by vpn-bot-rescue.service (a MANAGED_HOST_FILES
  # unit) and by the bot (sudo, exact verbs) — `required` on main: it is switched on from the
  # bot, and does nothing before. A changed copy restarts the unit where it runs.
  "scripts/vpn-bot-rescue|/usr/local/sbin/vpn-bot-rescue|required"
)
# The one helper that is EXECUTED by a systemd unit (warp-routes.service runs it),
# so a fresh binary only takes effect on restart. Refreshing it triggers a
# daemon-reload + `systemctl restart warp-routes` (guarded on pre-state below).
WARP_ROUTES_HELPER="/usr/local/sbin/vpn-bot-warp-routes"
WARP_ROUTES_UNIT="warp-routes.service"
# The MTProxy managed-mode wrapper's host copy (OUT_OF_REPO_HELPERS; mtproxy's ExecStart=).
MTPROXY_WRAPPER_DST="/opt/vpn-service/scripts/run-mtproxy-managed"
# The rescue bot's program (ExecStart= of its unit).
RESCUE_HELPER="/usr/local/sbin/vpn-bot-rescue"
RESCUE_UNIT="vpn-bot-rescue.service"
# The Hysteria2 fwmark helper is ALSO executed by a systemd oneshot
# (vpnbot-hy2-warp-mark.service). Unlike warp-routes it is re-applied on a
# was-active basis rather than only on a file change — see the rationale in
# install_out_of_repo_helpers where HY2_MARK_UNIT is re-applied.
HY2_MARK_UNIT="vpnbot-hy2-warp-mark.service"
# DELIBERATELY ABSENT: there is no SPLIT_UNIT / FAILSAFE_UNIT counterpart. The
# split helpers and warp-failsafe are refreshed on disk like every other entry but
# are NEVER re-applied by the deploy — see the rationale block in
# install_out_of_repo_helpers. Do not add one "for symmetry" with the two above.

# Host files whose content the REPO owns — "host state as code" (docs/host-state.md).
# The same idea as OUT_OF_REPO_HELPERS (the checkout holds the source, the host a
# copy), for configuration instead of executables, so every entry also says how a
# candidate is VALIDATED before it is installed and what has to happen once the
# installed copy actually changed. Phase 1 scans the entries of this host's role
# against origin/main ($WT), validates every candidate Phase 2 would install, and
# stops before any mutation on a candidate its validator refuses; Phase 2 stages
# every path (stage_host_paths), then installs, repairs and retires
# (install_managed_host_files); any later failure puts every path back
# (host_files_rollback). Phase 1 also reports every file in the scanned host
# directories that nothing here, in OUT_OF_REPO_HELPERS, in the role's deploy units,
# in a package or in deploy/host/known-unmanaged.list accounts for.
#
# Format per entry: "<src in checkout>|<dst>|<mode>|<owner:group>|<class>|<role>[|<opts>]"
#   class    validator (Phase 1, on the candidate)      after a change (Phase 2)
#     logrotate  logrotate -d: no ^error line             -
#     sysctl     every key exists under /proc/sys          sysctl -e -p <dst>
#                (module keys — nf_conntrack, mptcp —
#                 only WARN while the module is unloaded)
#     unit       systemd-analyze verify (advisory, as for   daemon-reload; a *.timer is
#                vpn-bot.service); drop-ins: [Section]      enable --now'ed if it was
#                structure only                             enabled or did not exist
#     journald   [Journal] section present                  restart systemd-journald
#     networkd   [Network] section present                  - (next networkd restart)
#     hook       <candidate> --dry-run exits 0              -
#     plain      - (a file installed verbatim)              - (nothing is reloaded)
#     resolved   [Resolve] section present                  try-reload-or-restart
#                                                           systemd-resolved, then
#                                                           `getent ahosts` must answer
#                                                           within RESOLVED_PROBE_WAIT s,
#                                                           or the deploy rolls back
#     ssh        sshd -t on sshd_config + the candidate;    daemon-reload + restart
#                socket drop-in: a ListenStream port        ssh.socket (ListenStream) /
#                A host copy that DIFFERS is never           reload ssh; then ssh must be
#                replaced without ALLOW_SSH_CHANGE=1         active and listening, or
#                (lockout risk) — Phase 1 refuses            the deploy rolls back
#     absent     RETIRED: the deploy guarantees the file is gone. src/mode/owner are
#                "-". Phase 1 FAILS if cron, a unit (/etc or /usr/lib, drop-ins too)
#                or .env still names the path or its basename; Phase 2 stages it,
#                `disable --now`s a unit file, then removes it. A retired
#                sshd_config.d file is followed by the same sshd -t + reload + port
#                check as an ssh change (a running sshd keeps the old setting).
#     pristine   the file goes back to the PACKAGE DEFAULT — never to content written
#                in the repo. src is where the default comes from:
#                  dpkg:<package>    a conffile of <package>: the .deb of the INSTALLED
#                                    version (${APT_ARCHIVES}, else `apt-get download
#                                    <pkg>=<ver>`), extracted with dpkg-deb; its md5
#                                    must be the one dpkg-query ${Conffiles} records
#                  ucf:<template>    a ucf-managed file: the package's template; its
#                                    md5 must be the one dpkg records for it (the
#                                    owning package's md5sums), and <dst> must be
#                                    registered in ${UCF_HASHFILE}
#                No copy, or a wrong md5 -> WARN "cannot restore", the file is left
#                alone, the deploy goes on. Phase 1 proves, before any mutation, that
#                the restore changes NOTHING effective: scripts/vpn-bot-host-check
#                --pre-install --pristine <dst>=<copy> compares every key of the
#                family with and without it (a key only the hand edit carries is a
#                FAIL), and for sshd_config `sshd -T` must be byte-for-byte the same
#                (that proof replaces ALLOW_SSH_CHANGE here). Phase 2 stages the old
#                copy, installs the default atomically (tmp + mv in the same dir), then
#                the family's post-action: journald.conf -> restart systemd-journald,
#                resolved.conf -> as class resolved, sshd_config -> as class ssh.
#                ONE OF THE TWO EXCEPTIONS to "deploy.sh never writes a conffile"
#                (CONFFILE_REPORT_PATHS): only a pristine entry, and only with a copy
#                the package manager's own md5 vouches for. The other is class danted.
#     danted     /etc/danted.conf, the operator's file with one region of the repo's:
#                the rules between the two markers of deploy/danted.conf.example (the
#                networks a SOCKS5 client may not reach). Only with render=danted: the
#                candidate is the HOST's file with that region put in, every other byte
#                as it is. `danted -V` reads a copy of it (its log lines turned to
#                stderr, or the reason would go to syslog). Then restart=@gate restarts
#                the SOCKS5 unit if it was active; a rollback puts the file back and
#                restarts it again.
#                THE OTHER EXCEPTION to "deploy.sh never writes a conffile" (it is one of
#                dante-server): the deploy owns the region, the operator the rest.
#                No candidate — the file has no `pass` rule or damaged markers, danted
#                refuses the result (an `external:` address that is not on the host now
#                included), there is no danted — is a WARN with the reason: the file and
#                the daemon are left alone and the deploy goes on. The next deploy tries
#                again; until then scripts/vpn-bot-host-check names the difference daily.
#     masked     the UNIT must stay masked: <dst> is ${SYSTEMD_UNIT_DIR}/<unit> and must be
#                a symlink to /dev/null — exactly what `systemctl mask <unit>` writes.
#                src/mode/owner are "-", no opts. Reversible by design (mask, never
#                purge: the package and its files stay). Phase 1 STOPS when anything
#                else sits at <dst> (an admin's unit file, a symlink elsewhere) — that
#                is a decision for a human. Phase 2 creates the symlink (ln -s, like
#                systemctl mask), daemon-reload, then stops the unit if it was active;
#                the rescan requires the mask. The rollback removes the symlink,
#                daemon-reloads and starts the unit again if it was active before.
#                scripts/vpn-bot-host-check judges the effect: LoadState=masked and not
#                running (MISMATCH otherwise; BEATEN when a higher-priority unit file
#                shadows the mask).
#   role     main | relay — an entry is invisible on a host of the other role.
#   opts     optional, ";"-separated:
#     gate=<PROTO>    the entry exists only while <PROTO>_ON=yes (resolve_backend_units,
#                     i.e. <PROTO>_ENABLED in .env); closed = not installed, not checked
#     when=<path>     the entry exists only on a host where <path> exists (same effect)
#     restart=-       a change restarts nothing, not even the unit itself (an operator-
#                     owned state the deploy must not re-apply: the WARP split layer)
#     restart=<u>[,<u>]  more units a change of this file restarts (a top-level
#                     *.service of class unit restarts itself; a template never does) —
#                     each only if it was active before the deploy, waited for like a
#                     sidecar (mh_restart_changed_units), restarted again on a rollback.
#                     @gate is the unit .env runs the protocol of gate= as
#                     (*_SERVICE_NAME), for a protocol whose unit may be renamed
#     render=service-env  src is deploy/service-env/<name>.keys, an allowlist: the
#                     candidate is the .env entries of those keys, copied verbatim, under
#                     a generated header with VPNBOT_SERVICE_ENV=<name>
#                     (deploy/service-env.py render). It is the EnvironmentFile= of the
#                     unit that runs <name>, so .env (BOT_TOKEN, ...) stays out of that
#                     process. Phase 1 names the keys that change, never a value.
#     enable=new      a *.service installed where it did not exist before is enabled
#                     and started (the gate says the feature is on); one that fails to
#                     start is disabled again with a WARNING — the feature never ran,
#                     so the deploy goes on. Without it a service is never enabled.
#     legacy=<path>   an older name of the same file: a byte-identical legacy copy is
#                     renamed to <dst> (no restart), a different one stops Phase 1
#     render=ssh-port src is a TEMPLATE: every line with @SSH_PORT@ is written once
#                     per port of the set the SSH port plan decided (SSH PORT below;
#                     scripts/vpn-bot-ssh-port render). The rendered copy is the
#                     candidate, compared, validated and installed like any repo file.
#                     A drift of such a file needs no ALLOW_SSH_CHANGE=1 exactly when
#                     the host copy is the rendering of the ports ssh listens on NOW:
#                     a migration step (both ports, or — proven — the new one alone).
#                     Any other difference is a hand edit: the knob, as for every ssh file.
#     render=reboot-offset  (relay) src is a TEMPLATE with one @REBOOT_TIME@: the
#                     relay's slot of the scheduled reboot, 01:00 UTC +
#                     RELAY_REBOOT_OFFSET_MIN of .env (scripts/vpn-relay-reboot render;
#                     the agent's reboot-offset-set writes the same bytes). A value
#                     outside 0..360 reads cannot-render, which stops Phase 1.
#     render=danted   (class danted) src is a TEMPLATE of which only the region between
#                     the markers is taken: the candidate is <dst> itself with that
#                     region put in or replaced (deploy/backend-config-sync.py
#                     render-danted). No candidate, or one danted refuses, reads
#                     cannot-apply: a WARN, never a stop.
#
# Files are installed VERBATIM (render=ssh-port: rendered, then verbatim): keep the
# repo copy byte-identical to the host copy you mean, or the first deploy reinstalls it. Completeness and the byte-for-byte pins of
# the ssh and unchanged sysctl files: tests/test_deploy_host_state.py.
#
# Byte-for-byte on the host is not "in effect": a drop-in another file outranks, a
# shadowed unit or a live value nobody applied is invisible to this registry. That is
# scripts/vpn-bot-host-check (HOST INVARIANTS below; docs/host-state.md#effective-state)
# — it reads THIS array, so every entry added here is checked for effect as well.
MANAGED_HOST_FILES=(
  # --- main ------------------------------------------------------------------
  "deploy/host/logrotate/xray|/etc/logrotate.d/xray|0644|root:root|logrotate|main"
  # Scheduled reboot. ExecStart reboots the host: the deploy only ever enables and
  # starts the TIMER, never the service.
  "deploy/host/systemd/even-day-reboot.service|/etc/systemd/system/even-day-reboot.service|0644|root:root|unit|main"
  "deploy/host/systemd/even-day-reboot-main-guard.conf|/etc/systemd/system/even-day-reboot.service.d/10-vpn-bot-guard.conf|0644|root:root|unit|main"
  "deploy/host/systemd/even-day-reboot.timer|/etc/systemd/system/even-day-reboot.timer|0644|root:root|unit|main"
  "deploy/host/sysctl/90-no-mptcp.conf|/etc/sysctl.d/90-no-mptcp.conf|0644|root:root|sysctl|main"
  "deploy/host/sysctl/99-bbr.conf|/etc/sysctl.d/99-bbr.conf|0644|root:root|sysctl|main"
  "deploy/host/sysctl/99-network-buffers.conf|/etc/sysctl.d/99-network-buffers.conf|0644|root:root|sysctl|main"
  "deploy/host/sysctl/99-swap-tuning.conf|/etc/sysctl.d/99-swap-tuning.conf|0644|root:root|sysctl|main"
  "deploy/host/sysctl/99-vpn-forwarding.conf|/etc/sysctl.d/99-vpn-forwarding.conf|0644|root:root|sysctl|main"
  # A second copy of net.ipv4.ip_forward=1 (99-vpn-forwarding.conf carries it).
  "-|/etc/sysctl.d/99-amneziawg.conf|-|-|absent|main"
  "deploy/host/journald/10-vpn-bot.conf|/etc/systemd/journald.conf.d/10-vpn-bot.conf|0644|root:root|journald|main"
  # == NETWORKD_DROPIN_SRC|NETWORKD_DROPIN_DST (pinned by the test suite).
  "deploy/networkd/10-keep-foreign-rules.conf|/etc/systemd/networkd.conf.d/10-keep-foreign-rules.conf|0644|root:root|networkd|main"
  # acme.sh's Le_ReloadCmd names this path; acme.sh itself is not touched. Only where
  # there is renewal material to fan out: subscription and Hysteria2 are optional, and
  # the hook's --dry-run (its validator) fails by design without the files.
  "deploy/vpn-bot-acme-reload.sh|/usr/local/sbin/acme-reload.sh|0755|root:root|hook|main|when=/etc/vpn-bot/tls/fullchain.pem"
  "deploy/host/ssh/00-root-key-only.conf|/etc/ssh/sshd_config.d/00-root-key-only.conf|0644|root:root|ssh|main"
  # The SSH port: two templates rendered from SSH_PORT (docs/host-state.md#the-ssh-port).
  # The socket's ListenStream= and the fallback's Port (+ LogLevel VERBOSE, the
  # journal proof); during a migration both carry the old port(s) and SSH_PORT.
  "deploy/host/ssh/ssh.socket-override.conf|/etc/systemd/system/ssh.socket.d/override.conf|0644|root:root|ssh|main|render=ssh-port"
  "deploy/host/ssh/00-vpn-bot-port.conf|/etc/ssh/sshd_config.d/00-vpn-bot-port.conf|0644|root:root|ssh|main|render=ssh-port"
  # Phase 2 of a proven migration outside a deploy; vpn-bot-host-check.service pulls
  # it in (Wants=), so the boot run and the daily run of its timer look for the proof.
  "deploy/host/systemd/vpn-bot-ssh-port.service|/etc/systemd/system/vpn-bot-ssh-port.service|0644|root:root|unit|main"
  # A UFW policy change nobody proved: kept with a proof, else reverted — after a reboot
  # too (vpn-bot-host-check.service pulls it in; docs/host-state.md#the-firewall-ufw).
  "deploy/host/systemd/vpn-bot-ufw-deadman.service|/etc/systemd/system/vpn-bot-ufw-deadman.service|0644|root:root|unit|main"
  # Only where SOCKS5 is enabled and not removed from the host: after an uninstall
  # (apt-get purge dante-server) this drop-in would otherwise come back, and the
  # "did not exist before -> enable + start" branch would try to start a danted that
  # is not installed any more.
  "deploy/danted-warp.conf|/etc/systemd/system/danted.service.d/vpn-bot-warp.conf|0644|root:root|unit|main|gate=SOCKS5"
  # The rules that keep SOCKS5 clients out of the server's own and private networks; the
  # rest of the file is the operator's (docs/proxy.md). Only where the file is: a new
  # installation gets it from the protocol installer.
  "deploy/danted.conf.example|/etc/danted.conf|0644|root:root|danted|main|gate=SOCKS5;when=/etc/danted.conf;render=danted;restart=@gate"
  # Only where MTProxy is enabled; vpnbot-managed.conf is the drop-in's old name.
  # (Replaces the mtproxy half of the Phase 1 unit-drift gate, which only reported.)
  "deploy/mtproxy-vpn-bot-managed.conf|/etc/systemd/system/mtproxy.service.d/vpn-bot-managed.conf|0644|root:root|unit|main|gate=MTPROTO;legacy=/etc/systemd/system/mtproxy.service.d/vpnbot-managed.conf"
  # Retired. The timer goes first so it is disabled before the service it triggers.
  "-|/etc/systemd/system/warp-sample.timer|-|-|absent|main"
  "-|/etc/systemd/system/warp-sample.service|-|-|absent|main"
  # Its job is deploy/vpn-bot-decoy-freshen.sh now. NOT site-freshen.py: that is the
  # deployment-local decoy rewriter (deploy/host/known-unmanaged.list).
  "-|/usr/local/sbin/site-freshen.sh|-|-|absent|main"
  # The host invariants check and its schedule: 5 min after boot, then daily.
  "deploy/host/systemd/vpn-bot-host-check.service|/etc/systemd/system/vpn-bot-host-check.service|0644|root:root|unit|main"
  "deploy/host/systemd/vpn-bot-host-check.timer|/etc/systemd/system/vpn-bot-host-check.timer|0644|root:root|unit|main"
  # The OS packages check (docs/packages.md): apt-get update + a simulated upgrade, daily;
  # its check.json is what «📦 Пакеты ОС» shows and what the bot tells about.
  "deploy/host/systemd/vpn-pkg-check.service|/etc/systemd/system/vpn-pkg-check.service|0644|root:root|unit|main"
  "deploy/host/systemd/vpn-pkg-check.timer|/etc/systemd/system/vpn-pkg-check.timer|0644|root:root|unit|main"
  # The guard of the security updates (docs/packages.md): while the bot installs them, Ubuntu
  # gets them back when they wait for 7 days. Does nothing without that choice.
  "deploy/host/systemd/vpn-pkg-security.service|/etc/systemd/system/vpn-pkg-security.service|0644|root:root|unit|main"
  "deploy/host/systemd/vpn-pkg-security.timer|/etc/systemd/system/vpn-pkg-security.timer|0644|root:root|unit|main"
  # The events of the decoy site (docs/site.md#events-by-a-schedule): every 5 minutes a look whether a
  # page is due. Does nothing on a site without a schedule.
  "deploy/host/systemd/vpn-bot-site-events.service|/etc/systemd/system/vpn-bot-site-events.service|0644|root:root|unit|main"
  "deploy/host/systemd/vpn-bot-site-events.timer|/etc/systemd/system/vpn-bot-site-events.timer|0644|root:root|unit|main"
  # The rescue bot (docs/rescue-bot.md). Never enabled by the deploy (no enable=new): the
  # superadmin switches it on in the bot, with a token of its own.
  "deploy/host/systemd/vpn-bot-rescue.service|/etc/systemd/system/vpn-bot-rescue.service|0644|root:root|unit|main"
  # cloud-init stays off: on a reboot it rewrote sshd_config.d and sudoers.d. Its two
  # files are retired so they cannot come back (both were removed by hand first).
  "deploy/host/cloud/cloud-init.disabled|/etc/cloud/cloud-init.disabled|0644|root:root|plain|main"
  "-|/etc/ssh/sshd_config.d/50-cloud-init.conf|-|-|absent|main"
  "-|/etc/sudoers.d/90-cloud-init-users|-|-|absent|main"
  # DNS of the main server (docs/host-state.md, "DNS on the main server"): a plain
  # resolv.conf (byte-identical to the host's) and resolved's upstreams as a drop-in.
  # /etc/systemd/resolved.conf itself goes back to the package default (pristine).
  "deploy/host/dns/resolv.conf|/etc/resolv.conf|0644|root:root|plain|main"
  "deploy/host/resolved/10-vpn-bot.conf|/etc/systemd/resolved.conf.d/10-vpn-bot.conf|0644|root:root|resolved|main"
  # Package defaults (class pristine): hand edits of these duplicate the repo drop-ins
  # above (SystemMaxUse, DNS/FallbackDNS) or, in sshd_config, are the provider's
  # active "PasswordAuthentication yes" / "PermitRootLogin yes" lines behind our
  # drop-in — a LATENT that stops Phase 1. Restored only when nothing effective changes.
  "dpkg:systemd|/etc/systemd/journald.conf|0644|root:root|pristine|main"
  "dpkg:systemd-resolved|/etc/systemd/resolved.conf|0644|root:root|pristine|main"
  "ucf:/usr/share/openssh/sshd_config|/etc/ssh/sshd_config|0644|root:root|pristine|main"
  # Host hygiene (docs/host-state.md#host-hygiene). packagecloud's speedtest-cli source
  # is broken — every `apt update` ends in E: — so its list is retired. Daemons a server
  # never needs are masked: mask, never purge (reversible, the package stays).
  "-|/etc/apt/sources.list.d/ookla_speedtest-cli.list|-|-|absent|main"
  "-|/etc/systemd/system/ModemManager.service|-|-|masked|main"
  "-|/etc/systemd/system/udisks2.service|-|-|masked|main"
  # snapd: nothing in this repo uses a snap (every component comes from apt or its own
  # installer under /usr/local). The socket first, so it cannot activate the service
  # between the two; the seeding oneshot with them.
  "-|/etc/systemd/system/snapd.socket|-|-|masked|main"
  "-|/etc/systemd/system/snapd.service|-|-|masked|main"
  "-|/etc/systemd/system/snapd.seeded.service|-|-|masked|main"
  # multipathd: the root of both hosts is a plain disk (sda1; `multipath -ll` empty,
  # measured 2026-11-16), so there is nothing for it to manage. The socket first, as
  # for snapd: it cannot activate the service between the two.
  "-|/etc/systemd/system/multipathd.socket|-|-|masked|main"
  "-|/etc/systemd/system/multipathd.service|-|-|masked|main"
  # Repo units of optional features (docs/host-state.md#units-of-optional-features).
  # A feature is "on" by a signal that already exists; where it is off, its units are
  # neither installed nor enabled (gated-off), and a service is never enabled by the
  # deploy except with enable=new. A changed *.service that was active is restarted.
  # Per-service environment files (render=service-env): each sidecar reads only its
  # allowlisted keys, never the whole .env (no BOT_TOKEN). Before the units that name
  # them, so a unit is never installed ahead of its EnvironmentFile=.
  "deploy/service-env/subscription.keys|/etc/vpn-bot/env/subscription.env|0640|root:vpn-bot|plain|main|gate=SUBSCRIPTION;render=service-env"
  "deploy/service-env/hy2-auth.keys|/etc/vpn-bot/env/hy2-auth.env|0640|root:vpn-bot|plain|main|gate=HYSTERIA2;render=service-env"
  "deploy/service-env/ip2asn.keys|/etc/vpn-bot/env/ip2asn.env|0640|root:vpn-bot|plain|main|when=/etc/systemd/system/vpn-bot-ip2asn.timer;render=service-env"
  # The subscription endpoint: on = SUBSCRIPTION_ENABLED in .env. The first install
  # enables and starts it (enable=new); later a sidecar restart picks up changes.
  "deploy/vpn-bot-subscription.service|/etc/systemd/system/vpn-bot-subscription.service|0644|root:root|unit|main|gate=SUBSCRIPTION;enable=new"
  # ip2asn refresh: on = its timer is installed (the operator's opt-in, docs/operations.md#anomaly-detection-ip-to-asn-database).
  "deploy/vpn-bot-ip2asn.service|/etc/systemd/system/vpn-bot-ip2asn.service|0644|root:root|unit|main|when=/etc/systemd/system/vpn-bot-ip2asn.timer"
  "deploy/vpn-bot-ip2asn.timer|/etc/systemd/system/vpn-bot-ip2asn.timer|0644|root:root|unit|main|when=/etc/systemd/system/vpn-bot-ip2asn.timer"
  # WARP: on = warp-routes.service is installed (docs/warp.md sets it up). The other
  # WARP units follow it; the reassert timer is enabled where it was not installed yet
  # (the docs' step), the services keep their enable state.
  "deploy/warp-routes.service|/etc/systemd/system/warp-routes.service|0644|root:root|unit|main|when=/etc/systemd/system/warp-routes.service"
  "deploy/warp-routes-reassert.service|/etc/systemd/system/warp-routes-reassert.service|0644|root:root|unit|main|when=/etc/systemd/system/warp-routes.service"
  "deploy/warp-routes-reassert.timer|/etc/systemd/system/warp-routes-reassert.timer|0644|root:root|unit|main|when=/etc/systemd/system/warp-routes.service"
  # Never restarted by the deploy (restart=-): the split layer's on/off state is the
  # operator's (install_out_of_repo_helpers, "EXPLICIT EXCEPTION"), and the failsafe
  # is a boot watchdog. A changed file takes effect at their next start.
  "deploy/warp-failsafe.service|/etc/systemd/system/warp-failsafe.service|0644|root:root|unit|main|when=/etc/systemd/system/warp-routes.service;restart=-"
  # The failsafe runs from its timer, 75 s after the boot (Z11-030): installed and
  # enabled like every managed timer; the service's old boot link is retired below.
  "deploy/warp-failsafe.timer|/etc/systemd/system/warp-failsafe.timer|0644|root:root|unit|main|when=/etc/systemd/system/warp-routes.service"
  "-|/etc/systemd/system/multi-user.target.wants/warp-failsafe.service|-|-|absent|main"
  "deploy/vpn-bot-warp-split.service|/etc/systemd/system/vpn-bot-warp-split.service|0644|root:root|unit|main|when=/etc/systemd/system/warp-routes.service;restart=-"
  "deploy/mtproxy-warp.conf|/etc/systemd/system/mtproxy.service.d/vpn-bot-warp.conf|0644|root:root|unit|main|gate=MTPROTO;when=/etc/systemd/system/warp-routes.service"
  # Hysteria2's WARP mark: where the protocol installer put its helper (it installs the
  # helper and this unit together, only on a WARP host).
  "deploy/vpnbot-hy2-warp-mark.service|/etc/systemd/system/vpnbot-hy2-warp-mark.service|0644|root:root|unit|main|gate=HYSTERIA2;when=/usr/local/sbin/vpnbot-hy2-warp-mark"
  # Hysteria2 restarts after a crash (Z08-022). The units themselves stay upstream's
  # (the protocol installer keeps a differing one); a drop-in per unit file that is
  # there, the template included. No gate: the drop-in follows the unit file.
  "deploy/hysteria/10-vpnbot-restart.conf|/etc/systemd/system/hysteria-server.service.d/10-vpnbot-restart.conf|0644|root:root|unit|main|when=/etc/systemd/system/hysteria-server.service"
  "deploy/hysteria/10-vpnbot-restart.conf|/etc/systemd/system/hysteria-server@.service.d/10-vpnbot-restart.conf|0644|root:root|unit|main|when=/etc/systemd/system/hysteria-server@.service"
  # --- relay -----------------------------------------------------------------
  # Key-only login, only where root keeps a key of a PERSON's (gate=PERSONAL_KEY: a line
  # without command= in authorized_keys — RELAY PERSONAL KEY below). Without one it is
  # neither installed nor judged; one already there stays (the gate is closed, not retired).
  "deploy/host/ssh/00-vpnrelay-keyonly.conf|/etc/ssh/sshd_config.d/00-vpnrelay-keyonly.conf|0644|root:root|ssh|relay|gate=PERSONAL_KEY"
  # Local forwarding only: a relay abroad forwards the bot's jump key to the relays in Russia,
  # and nothing may open a listener (-R, TCP or Unix socket) — docs/relay.md.
  "deploy/host/ssh/00-vpnrelay-forwarding.conf|/etc/ssh/sshd_config.d/00-vpnrelay-forwarding.conf|0644|root:root|ssh|relay"
  "deploy/host/ssh/ssh.socket-override.conf|/etc/systemd/system/ssh.socket.d/override.conf|0644|root:root|ssh|relay|render=ssh-port"
  "deploy/host/ssh/00-vpn-bot-port.conf|/etc/ssh/sshd_config.d/00-vpn-bot-port.conf|0644|root:root|ssh|relay|render=ssh-port"
  "deploy/host/systemd/vpn-bot-ssh-port.service|/etc/systemd/system/vpn-bot-ssh-port.service|0644|root:root|unit|relay"
  "ucf:/usr/share/openssh/sshd_config|/etc/ssh/sshd_config|0644|root:root|pristine|relay"
  "deploy/host/systemd/vpn-bot-host-check.service|/etc/systemd/system/vpn-bot-host-check.service|0644|root:root|unit|relay"
  "deploy/host/systemd/vpn-bot-host-check.timer|/etc/systemd/system/vpn-bot-host-check.timer|0644|root:root|unit|relay"
  # The OS packages check (docs/packages.md): the agent's `status` carries its summary.
  "deploy/host/systemd/vpn-pkg-check.service|/etc/systemd/system/vpn-pkg-check.service|0644|root:root|unit|relay"
  "deploy/host/systemd/vpn-pkg-check.timer|/etc/systemd/system/vpn-pkg-check.timer|0644|root:root|unit|relay"
  # The guard of the security updates, as on main.
  "deploy/host/systemd/vpn-pkg-security.service|/etc/systemd/system/vpn-pkg-security.service|0644|root:root|unit|relay"
  "deploy/host/systemd/vpn-pkg-security.timer|/etc/systemd/system/vpn-pkg-security.timer|0644|root:root|unit|relay"
  # Host plumbing as on main: the journal's cap (SystemMaxUse) and the swap tuning — same
  # files. Of main's network sysctls only what acts on FORWARDED traffic, in a file of its
  # own (the backlog, fq): a relay terminates no client TCP, so main's socket buffers,
  # somaxconn, BBR and the MPTCP switch stay main's (docs/host-state.md, relay).
  "deploy/host/journald/10-vpn-bot.conf|/etc/systemd/journald.conf.d/10-vpn-bot.conf|0644|root:root|journald|relay"
  "deploy/host/sysctl/99-swap-tuning.conf|/etc/sysctl.d/99-swap-tuning.conf|0644|root:root|sysctl|relay"
  "deploy/host/sysctl/99-relay-forwarding.conf|/etc/sysctl.d/99-relay-forwarding.conf|0644|root:root|sysctl|relay"
  # Scheduled reboot, main's two units, moved by RELAY_REBOOT_OFFSET_MIN in .env (01:00
  # UTC + the offset; docs/relay.md «Scheduled reboot») so main and the relays
  # never reboot at once. The timer's drop-in is a TEMPLATE (render=reboot-offset:
  # scripts/vpn-relay-reboot render); the service's drop-in skips a run while an update,
  # a rollback, a deploy or an SSH port migration runs. The deploy enables the timer,
  # never the service; a changed slot restarts the timer (re-armed, nothing runs).
  "deploy/host/systemd/even-day-reboot.service|/etc/systemd/system/even-day-reboot.service|0644|root:root|unit|relay"
  "deploy/host/systemd/even-day-reboot-relay-guard.conf|/etc/systemd/system/even-day-reboot.service.d/10-vpnrelay-guard.conf|0644|root:root|unit|relay"
  "deploy/host/systemd/even-day-reboot.timer|/etc/systemd/system/even-day-reboot.timer|0644|root:root|unit|relay"
  "deploy/host/systemd/even-day-reboot-relay-offset.conf|/etc/systemd/system/even-day-reboot.timer.d/10-vpnrelay-offset.conf|0644|root:root|unit|relay|render=reboot-offset;restart=even-day-reboot.timer"
  "deploy/host/cloud/cloud-init.disabled|/etc/cloud/cloud-init.disabled|0644|root:root|plain|relay"
  "-|/etc/ssh/sshd_config.d/50-cloud-init.conf|-|-|absent|relay"
  "-|/etc/sudoers.d/90-cloud-init-users|-|-|absent|relay"
  # Host hygiene, as on main.
  "-|/etc/apt/sources.list.d/ookla_speedtest-cli.list|-|-|absent|relay"
  "-|/etc/systemd/system/ModemManager.service|-|-|masked|relay"
  "-|/etc/systemd/system/udisks2.service|-|-|masked|relay"
  # The relay has no snap either (none installed, measured 2026-11-16; snapd.socket was
  # active). The socket first, as on main.
  "-|/etc/systemd/system/snapd.socket|-|-|masked|relay"
  "-|/etc/systemd/system/snapd.service|-|-|masked|relay"
  "-|/etc/systemd/system/snapd.seeded.service|-|-|masked|relay"
  "-|/etc/systemd/system/multipathd.socket|-|-|masked|relay"
  "-|/etc/systemd/system/multipathd.service|-|-|masked|relay"
)
# --------------------------------------------------------------------------- #
# SSH PORT — SSH_PORT in .env, both roles (docs/host-state.md#the-ssh-port)
# --------------------------------------------------------------------------- #
# scripts/vpn-bot-ssh-port owns the decision; this script asks it in Phase 1 (`plan`,
# read-only, from the checkout being deployed) and acts on the answer:
#   steady   ssh listens on SSH_PORT only: the two render=ssh-port files carry it
#   start    phase 1: the files carry the old port(s) AND SSH_PORT; main opens SSH_PORT
#            in UFW first (firewall-open); after the install `record start` writes
#            the state file
#   wait     phase 1, no proof yet: nothing changes (the files stay on both ports)
#   finish   proven: the files carry SSH_PORT alone, `record finish`, the old port is
#            closed in UFW (firewall-close; a rule it cannot remove is only a note)
#   cancel   SSH_PORT went back to the old port before a proof: the unproven one goes
# A refusal (SSH_PORT not a port, the port of a service of this role or of another
# listener, ssh.socket not active) stops Phase 1: nothing is changed. The post-check of
# the socket change (mh_ssh_apply) requires exactly the planned ports; any failure is
# rollback_now — the old files, the old state file, the UFW rule removed again.
# After DEPLOY OK a plan in phase 1 starts vpn-bot-ssh-port.service once: a relay
# whose filter main's probe just confirmed finishes without waiting for a timer.
SSH_PORT_HELPER_REL="scripts/vpn-bot-ssh-port"
SSH_PORT_UNIT="vpn-bot-ssh-port.service"
SSH_PORT_ROOT="${SSH_PORT_ROOT:-}"     # tests: the helper reads and writes host paths under it
SSH_PORT_HELPER=""                     # Phase 1 copies the checkout's helper into MH_CAND_DIR
SSH_PLAN_ACTION=""; SSH_PLAN_PORT=""; SSH_PLAN_CURRENT=""; SSH_PLAN_LISTEN=""; SSH_PLAN_FROM=""
SSH_PLAN_TO=""; SSH_PLAN_PROOF=""; SSH_PLAN_PROOF_DETAIL=""; SSH_PLAN_STATUS=""; SSH_PLAN_ERROR=""
SSH_FW_OPENED=0                        # Phase 2 opened SSH_PLAN_TO in UFW (rollback undoes it)
# --------------------------------------------------------------------------- #
# RELAY PERSONAL KEY — no key-only login without a key of the operator's
# (docs/relay.md «No personal key, no key-only»)
# --------------------------------------------------------------------------- #
# A relay's root authorized_keys holds the agent's line and (abroad) the jump line, both
# with command=; a PERSON logs in only with a line without it. he3, 2026-12-18: the deploy
# moved ssh 22 -> 54321 and installed 00-vpnrelay-keyonly.conf with only those two lines
# there — no password, no key of the operator's, no shell. Phase 1 (relay, not a release
# rollback) asks the checkout's vpn-bot-ssh-port `personal-keys` (the agent's rule):
#   >= 1  PERSONAL_KEY_ON=yes — the key-only drop-in is installed and judged as before
#   0     PERSONAL_KEY_ON=no  — its entry (gate=PERSONAL_KEY) reads gated-off: not
#         installed, not judged (a copy already there stays); the SSH port plan says
#         `keyless` for a start or a finish, so the port does not move either; the deploy
#         goes on and says so: [deploy:warn no_personal_key] (the bot shows it in bold,
#         with «🔑 Добавить мой SSH-ключ»)
#   ?     the helper could not tell: as 0 (the safe side), with a WARN
PERSONAL_KEY_ON=""                     # yes | no — the gate of the key-only drop-in (relay)
RELAY_PERSONAL_KEYS=""                 # the count Phase 1 found ("" = not asked)
SSH_FINAL_STATUS=""
declare -A MH_SSH_STEP=()              # dst -> 1: an ssh drift that is a migration step; "comments": only comments differ
# --------------------------------------------------------------------------- #
# UFW — the main server's firewall, computed (docs/host-state.md#the-firewall-ufw)
# --------------------------------------------------------------------------- #
# scripts/vpn-bot-ufw-apply owns the rule set: the module table (a module is in it while
# .env enables it and it has no uninstall marker), the ssh ports (SSH PORT above: the
# plan's listen set — both ports during a migration), deploy/host/ufw/extra.list and the
# default policies of deploy/host/ufw/policy (routed is never touched). Each rule of the
# set carries the comment 'vpn-bot:<module|ssh|extra>'; nobody types `ufw allow`.
#   Phase 1  `plan` from the checkout, read-only: the section «UFW» and the report. It
#            stops (PHASE1_ONLY=1: reported) on a refused plan (extra.list, policy,
#            .env), on a main server without ufw, and on a public listener the set
#            neither allows nor declares closed — Phase 2 would roll back on it anyway.
#   Phase 2  `save` right after the helpers are installed (before the SSH port opens
#            anything), `apply` after the host files and the SSH port state, then
#            `listeners`; a failure is rollback_now, and the rollback `restore`s the
#            saved state (files, enabled or not, a dead-man this deploy armed stopped).
# An ordinary deploy changes no policy and needs no dead-man; enabling an inactive ufw
# or a new incoming policy is armed with one and stays only with a proof (a new ssh
# connection from outside in the sshd log, «Подтвердить» in the bot) — DEPLOY OK then
# says "dead-man: PENDING CONFIRM (reverts at ...)". Main only: a relay's input filter
# is vpnrelay_input (vpn-relay-apply).
UFW_HELPER_REL="scripts/vpn-bot-ufw-apply"
UFW_ROOT="${UFW_ROOT:-}"          # tests: the helper reads and writes host paths under it
UFW_HELPER=""                     # Phase 1 copies the checkout's helper into MH_CAND_DIR
UFW_PLAN_OUT=""                   # the Phase 1 plan, key=value lines
UFW_PLAN_RC=""
UFW_SAVED=0                       # Phase 2 saved the UFW state: the rollback restores it
UFW_SNAPSHOT=""
UFW_FINAL_STATUS=""
# Host-file knobs. The paths are overridable for the DEPLOY_SELFTEST suites only.
ALLOW_SSH_CHANGE="${ALLOW_SSH_CHANGE:-0}"      # see the ENVIRONMENT KNOBS block
SSHD_CONFIG="${SSHD_CONFIG:-/etc/ssh/sshd_config}"
SSH_UNIT="${SSH_UNIT:-ssh.service}"
SSH_SOCKET_UNIT="${SSH_SOCKET_UNIT:-ssh.socket}"
SSH_LISTEN_WAIT="${SSH_LISTEN_WAIT:-10}"      # seconds the post-change port check retries
SYSTEMD_UNIT_DIR="${SYSTEMD_UNIT_DIR:-/etc/systemd/system}"
PROC_SYS="${PROC_SYS:-/proc/sys}"
KNOWN_UNMANAGED_LIST="deploy/host/known-unmanaged.list"   # checkout-relative
# Where Phase 1 looks for host files nothing accounts for (globs allowed). Symlinks
# and *.wants/*.requires/*.upholds links are never reported.
UNMANAGED_SCAN_DIRS=(
  /etc/systemd/system /etc/sysctl.d /usr/local/sbin /usr/local/bin /etc/logrotate.d
  /etc/cron.d /var/spool/cron/crontabs /etc/ssh/sshd_config.d /etc/nginx/conf.d
  "/etc/systemd/*.conf.d"
)
# What may still name a retired (absent-class) file — the reference guard reads these
# recursively, plus ${ENV_FILE}. /var/spool/cron covers root's crontab.
ABSENT_REF_PATHS=(/etc/crontab /etc/cron.d /var/spool/cron /etc/systemd/system /usr/lib/systemd/system)
# dpkg conffiles the report says are locally modified. The deploy never writes a
# conffile — with TWO exceptions: a class pristine entry, and only with a copy of the
# package default that dpkg's own md5 vouches for (never content written in the repo);
# and the repo's own region of /etc/danted.conf (class danted), the rest byte for byte.
CONFFILE_REPORT_PATHS=(/etc/systemd/journald.conf /etc/systemd/resolved.conf)
# Class pristine: where the package default comes from (paths overridable for the
# DEPLOY_SELFTEST suites only). `apt-get download` runs under `timeout` for this many
# seconds; every file lands in the deploy's private work directory (MH_CAND_DIR).
APT_ARCHIVES="${APT_ARCHIVES:-/var/cache/apt/archives}"
UCF_HASHFILE="${UCF_HASHFILE:-/var/lib/ucf/hashfile}"
PRISTINE_DOWNLOAD_TIMEOUT="${PRISTINE_DOWNLOAD_TIMEOUT:-120}"
# Class resolved: after the drop-in changed, `getent ahosts <host>` must answer within
# this many seconds (retried once a second), or the deploy rolls back.
RESOLVED_UNIT="${RESOLVED_UNIT:-systemd-resolved}"
RESOLVED_PROBE_HOST="${RESOLVED_PROBE_HOST:-github.com}"
RESOLVED_PROBE_WAIT="${RESOLVED_PROBE_WAIT:-10}"
# --------------------------------------------------------------------------- #
# HOST INVARIANTS — scripts/vpn-bot-host-check (docs/host-state.md#effective-state)
# --------------------------------------------------------------------------- #
# Phase 1 runs the checkout's copy with --pre-install: the host judged as Phase 2 is
# about to leave it (every repo file in place, every retired file gone), read-only.
#   BEATEN, MISMATCH                                           -> FAIL (nothing changed)
#   LATENT on an sshd auth key (HOST_CHECK_SSHD_AUTH_KEYS) not
#     in deploy/host/accepted-overrides.list                   -> FAIL
#   a class pristine file Phase 2 restores (--pristine): MISMATCH
#     of family pristine (the restore would change a key), or no
#     OK row for it (no effect proof)                          -> FAIL
#   any other LATENT, WARN                                     -> WARN
# PHASE1_ONLY=1 reports a FAIL instead of stopping, like the other drift gates. There
# is NO knob past a FAIL: fix the host (or the repo); a LATENT that is meant to stay
# goes into accepted-overrides.list — the one sanctioned way to accept it.
# Phase 2 runs it again after the host files and the unit are installed, before the
# bot starts, and writes HOST_CHECK_STATE; a BEATEN or MISMATCH rolls back (rollback_now,
# the ssh gate's path). Both reports carry the rows. The paths are overridable for the
# DEPLOY_SELFTEST suites only.
HOST_CHECK_BIN="${HOST_CHECK_BIN:-}"     # empty = <checkout>/scripts/vpn-bot-host-check
HOST_CHECK_ROOT="${HOST_CHECK_ROOT:-}"   # empty = the real host (tests: a fixture root)
HOST_CHECK_STATE="${HOST_CHECK_STATE:-/var/lib/vpn-bot-host-check/last.json}"
HOST_CHECK_SSHD_AUTH_KEYS=(passwordauthentication kbdinteractiveauthentication permitrootlogin
                           permitemptypasswords pubkeyauthentication authenticationmethods)
# Test fence. deploy.sh runs the pytest suite AS ROOT on the production host in
# Phase 1, so under DEPLOY_SELFTEST=1 every host-file writer refuses a path outside
# this directory: a test that forgot to override MANAGED_HOST_FILES fails loudly
# instead of rewriting the real /etc/ssh.
MH_SELFTEST_ROOT="${MH_SELFTEST_ROOT:-}"

BOT_UNIT="vpn-bot.service"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-60}"
# Seconds the started bot must then stay active with no restart (bot_stay_up_window):
# under Type=simple is-active is true at fork, before a broken build has had time to die.
HEALTH_SETTLE="${HEALTH_SETTLE:-15}"
# Post-start schema gate: how long to wait for bootstrap() to apply migrations up
# to the deployed code's CURRENT_SCHEMA_VERSION (schema_version is polled every 2s
# over this window — is-active goes true before migrations run under Type=simple,
# so a single read would race the migration). SQLITE_BUSY_TIMEOUT_MS is the sqlite3
# CLI busy-wait (matches the bot's own `PRAGMA busy_timeout = 5000`) so a transient
# SQLITE_BUSY while the bot writes is waited out, never misread as an unreadable DB.
SCHEMA_WAIT_TIMEOUT="${SCHEMA_WAIT_TIMEOUT:-60}"
SQLITE_BUSY_TIMEOUT_MS="${SQLITE_BUSY_TIMEOUT_MS:-5000}"
# How many journal lines to dump when the bot is caught crash-looping during the
# schema wait. Enough to carry a full Python traceback out of bootstrap().
CRASH_JOURNAL_LINES="${CRASH_JOURNAL_LINES:-40}"

# --------------------------------------------------------------------------- #
# Output helpers
# --------------------------------------------------------------------------- #
log()  { printf '[deploy] %s\n' "$*"; }
warn() { printf '[deploy][WARN] %s\n' "$*" >&2; }
die()  { printf '[deploy][FAIL] %s\n' "$*" >&2; deploy_stop_of_die "$*" >&2; deploy_result_failed >&2; exit 1; }

# --------------------------------------------------------------------------- #
# Step and result markers (docs/deployment.md «Step and result markers»)
# --------------------------------------------------------------------------- #
# Machine-readable lines, never translated, one per event:
#   [deploy:step <i>/<n> <name>]                         a step begins
#   [deploy:skip <name>] <why>                           a step is skipped (tests: a stamp, or
#                                                        «CI green: run <id>, commit <sha12>»)
#   [deploy:tests total=<N>]                             the tests the gate collected
#   [deploy:warn <code>] <text>                          DEPLOY OK with a finding to show
#                                                        (upstream_preexisting, flaky_tests,
#                                                        tests_unlimited, ci_audit)
#   [deploy:stop <code>] {"file","hash","text",…}        what stopped it (below)
#   [deploy:result ok|noop]                              green / nothing to deploy
#   [deploy:result failed step=<name> reason=<class>]    why it stopped
# Readers: the relay agent's `update` (scripts/vpn-relay-agent) and the setup wizard's
# `update` (scripts/wizard/vpn-bot-wizard-update) take the CAUSE they report to the bot
# from the result line, and the bot's progress view the step lines. A target whose
# deploy.sh predates them prints none: the readers fall back to the text.
# The step after a relay's handover starts over (the target's own copy runs): a reader
# takes the LAST step line as the current one.
DEPLOY_STEPS=(preflight fetch tests checks backup install restart verify)
# PHASE1_ONLY=1 runs the first four only.
DEPLOY_PHASE1_STEPS=4
# reason=<class>, the closed set the readers map to a message (tests pin it):
#   busy        another deploy holds the lock         fetch     git fetch failed
#   dns         git fetch failed: the host resolves no names (vpn-relay-netcheck / git's
#               «Could not resolve host»)
#   egress      git fetch failed: the host reaches too few independent networks — its
#               hoster's network is down (vpn-relay-netcheck)
#   preflight   a precondition before the tests       no_venv   no ensurepip / test venv
#   tests       ruff / compileall / pytest failed     checks    a Phase 1 gate stopped it
#               (they ran here: there was no verdict            (the smoke among them)
#               of CI)
#   tests_oom   pytest went over its memory limit and was killed in its own cgroup
#               (phase1_oom_die: no re-run; the limit, the peak, the test that ran)
#   ci_pending  CI still runs for this commit         ci_failed CI is red for this commit
#   db_migration  the new version does not migrate a copy of the live database
#   upstream    relay: the upstream stopped answering after the restart (rolled back)
#   rolled_back a Phase 2 step failed, rolled back    failed    anything else
# shellcheck disable=SC2034  # read by the tests and the readers' parity check, not here
DEPLOY_FAIL_REASONS=(busy fetch dns egress preflight no_venv tests tests_oom ci_pending ci_failed checks db_migration upstream rolled_back failed)
DEPLOY_STEP=""
# Set right before a die/rollback_now whose cause the step alone does not tell.
DEPLOY_FAIL_REASON=""
DEPLOY_RESULT_DONE=0
# Phase 1's tests that failed in the full run and passed when only they were run
# again (phase1_pytest): the deploy goes on, DEPLOY OK and [deploy:warn flaky_tests] say so.
declare -a PHASE1_FLAKY=()

step() {
  local name="$1" i n=${#DEPLOY_STEPS[@]} at=0
  [[ "${PHASE1_ONLY:-0}" == "1" ]] && n=$DEPLOY_PHASE1_STEPS
  for i in "${!DEPLOY_STEPS[@]}"; do
    if [[ "${DEPLOY_STEPS[$i]}" == "$name" ]]; then at=$(( i + 1 )); break; fi
  done
  DEPLOY_STEP="$name"
  printf '[deploy:step %d/%d %s]\n' "$at" "$n" "$name"
}
step_skip() { printf '[deploy:skip %s] %s\n' "$1" "$2"; }
deploy_warn_marker() { printf '[deploy:warn %s] %s\n' "$1" "$2"; }

# --------------------------------------------------------------------------- #
# Stops — what stopped a deploy before any change (docs/deployment.md «Stops»)
# --------------------------------------------------------------------------- #
# One line per finding, never translated:
#   [deploy:stop <code>] {"file": …, "hash": …, "text": …, "host": […], "repo": […]}
#     file  what it is about ("" = nothing of the host)
#     hash  the first 16 hex of a sha256 of the finding: the same finding has the same
#           hash, a changed one another (DRIFT_ACCEPTED below)
#     text  one line for a person, English, without secrets
#     host / repo  up to three lines each: what is on the host, what the repo has
#           (ci_pending, ci_failed: `file` is the link to the run, `repo` the failed jobs)
# and, for a file that differs, its whole diff (without secrets):
#   [deploy:diff <code> <hash>] <file>
#   | <a line of the diff>
#   [deploy:diff end]
# PHASE1_ONLY=1 prints EVERY stop of the checks and goes on (a real deploy stops on the
# first). The codes are a closed set (tests/test_deploy_stops.py compares it with the bot's
# texts); a die before Phase 2 names its code in STOP="<code> [<file>]" right before the
# call. The reasons that say it all by themselves (busy, fetch, dns, egress, no_venv,
# tests, tests_oom) have no stop line.
# shellcheck disable=SC2034  # read by the tests and the bot's parity check, not here
DEPLOY_STOP_CODES=(
  not_root node_role deploy_args tools_missing app_dir tmp_files dirty_tree branch_held
  venv_missing disk_space repo_file log_dir env_optimize env_model env_ports model_switch
  nonroot_setup unit_invalid unit_hardening sudoers unit_drift hy2_auth_unit
  config_xray config_awg config_hysteria config_unreadable
  host_file host_mask host_file_legacy ssh_config ssh_port
  host_check host_beaten host_mismatch host_latent host_effect ufw_plan ufw_listener
  rollback_archive rollback_refused relay_release relay_ruleset relay_backup
  ci_pending ci_failed smoke db_migration other
)
DEPLOY_STOPS=0       # stop lines printed so far
DRIFT_HASH=""; DRIFT_HOST="[]"; DRIFT_REPO="[]"; DRIFT_DIFF=""   # drift_sides' answer

# Which finding a bypass knob (ALLOW_*) covers: DRIFT_ACCEPTED="<code>:<hash>,…" makes an
# ALLOW_* knob cover exactly these findings — another one, or one that changed since it
# was shown, still stops the deploy. Empty: the knob covers everything it is for.
DRIFT_ACCEPTED="${DRIFT_ACCEPTED:-}"

# Is the finding $1 (code) $2 (hash) let through by the knob whose value is $3?
drift_allowed() {
  [[ "$3" == "1" ]] || return 1
  [[ -z "$DRIFT_ACCEPTED" || ",${DRIFT_ACCEPTED}," == *",${1}:${2},"* ]]
}

# Secrets out of a line: a secret-named field's value, long hex, 32 bytes in base64.
stop_redact() {
  LC_ALL=C sed -E \
    -e 's/([A-Za-z0-9_]*([Tt]oken|TOKEN|[Pp]assword|PASSWORD|[Ss]ecret|SECRET|[Pp]rivate_?[Kk]ey|PRIVATE_KEY|API_KEY)["'"'"']?[[:space:]]*[:=][[:space:]]*["'"'"']?)[^][:space:],;"'"'"'}]+/\1***/g' \
    -e 's/[0-9a-fA-F]{32,}/***/g' -e 's/[A-Za-z0-9+/_-]{43}=/***/g'
}

# $1 as a JSON string: one line, no control characters, at most $2 (300) bytes.
json_str() {
  local v
  v="$(printf '%s' "$1" | LC_ALL=C tr '\n\r\t' '   ' | LC_ALL=C tr -d '\000-\037\177' | stop_redact)"
  v="${v:0:${2:-300}}"
  v="${v//\\/\\\\}"; v="${v//\"/\\\"}"
  printf '"%s"' "$v"
}

stop_hash() { printf '%s\n' "$@" | sha256sum | cut -c1-16; }

# One stop line. $1 code, $2 file, $3 text[, $4 hash][, $5 host, $6 repo: JSON lists].
deploy_stop() {
  local hash="${4:-}"
  [[ -n "$hash" ]] || hash="$(stop_hash "$1" "$2" "$3")"
  DEPLOY_STOPS=$(( DEPLOY_STOPS + 1 ))
  printf '[deploy:stop %s] {"file":%s,"hash":"%s","text":%s,"host":%s,"repo":%s}\n' \
    "$1" "$(json_str "$2")" "$hash" "$(json_str "$3")" "${5:-[]}" "${6:-[]}"
}

# die's own: a deploy that stops before Phase 2 names the code of its caller's STOP. A
# reason that says it all has none, nor a die after a stop line of its own.
deploy_stop_of_die() {
  (( DEPLOY_RESULT_DONE == 0 )) || return 0
  case "${PHASE:-preflight}" in preflight) ;; *) return 0 ;; esac
  if [[ -z "${STOP:-}" ]]; then
    (( DEPLOY_STOPS == 0 )) || return 0
    case "$(deploy_fail_reason)" in preflight|checks) ;; *) return 0 ;; esac
  fi
  local code="${STOP:-other}"
  deploy_stop "${code%% *}" "$( [[ "$code" == *' '* ]] && printf '%s' "${code#* }" )" "$1"
}

# A gate of the checks said no. PHASE1_ONLY=1: the stop line, a warning, and on to the
# next check; a real deploy: the stop line and die with the same message.
phase1_stop() {   # $1 code, $2 file, $3 message[, $4 hash, $5 host, $6 repo]
  deploy_stop "$@"
  phase1_stop_end "$1${2:+ $2}" "$3"
}
# The same for a gate that printed the stop lines of its findings itself.
phase1_stop_end() {   # $1 what (the report's word), $2 message
  phase1_would_stop "$1"
  if [[ "$PHASE1_ONLY" == "1" ]]; then
    warn "$2"
    warn "PHASE1_ONLY=1: reported, not fatal in inspection mode — a real deploy stops here"
    return 0
  fi
  die "$2"
}

# The two sides of a file that differs, through the checkout's deploy/drift-report.py:
# sets DRIFT_HASH, DRIFT_HOST, DRIFT_REPO (JSON lists of their changed lines) and
# DRIFT_DIFF (the redacted diff). $1 code, $2 the file's name for the report, $3 the host's
# copy, $4 the repo's. A checkout without the tool: the hash alone.
drift_sides() {
  local tool="${WT:-$APP_DIR}/deploy/drift-report.py" out=""
  DRIFT_HOST="[]"; DRIFT_REPO="[]"; DRIFT_DIFF=""
  DRIFT_HASH="$( { printf '%s\n%s\n' "$1" "$2"; cat -- "$3" || true; printf '\n--\n'; cat -- "$4" || true; } 2>/dev/null | sha256sum | cut -c1-16)"
  [[ -f "$tool" ]] || return 0
  out="$(python3 -I "$tool" files "$3" "$4" 2>/dev/null)" || return 0
  { IFS= read -r DRIFT_HOST; IFS= read -r DRIFT_REPO; IFS= read -r -d '' DRIFT_DIFF || true; } <<< "$out"
  [[ "$DRIFT_HOST" == "["*"]" && "$DRIFT_REPO" == "["*"]" ]] || { DRIFT_HOST="[]"; DRIFT_REPO="[]"; DRIFT_DIFF=""; }
}

# The whole diff of a finding, for the caller's file. $1 code, $2 hash, $3 file, $4 diff.
deploy_stop_diff() {
  [[ -n "$4" ]] || return 0
  printf '[deploy:diff %s %s] %s\n' "$1" "$2" "$3"
  printf '%s\n' "$4" | sed 's/^/| /'
  printf '[deploy:diff end]\n'
}

# The reason=<class> of a failure now: an explicit DEPLOY_FAIL_REASON, else a failure
# while the rollback is armed (Phase 2), else the step (a die in `fetch` after the
# fetch itself worked is a precondition: the fetch sets its own reason).
deploy_fail_reason() {
  if [[ -n "$DEPLOY_FAIL_REASON" ]]; then printf '%s' "$DEPLOY_FAIL_REASON"; return 0; fi
  if [[ "${PHASE:-}" == "armed" ]]; then printf 'rolled_back'; return 0; fi
  case "$DEPLOY_STEP" in
    ""|preflight|fetch) printf 'preflight' ;;
    tests|checks) printf '%s' "$DEPLOY_STEP" ;;
    *) printf 'failed' ;;
  esac
}

deploy_result_failed() {
  (( DEPLOY_RESULT_DONE == 0 )) || return 0
  DEPLOY_RESULT_DONE=1
  printf '[deploy:result failed step=%s reason=%s]\n' "${DEPLOY_STEP:-preflight}" "$(deploy_fail_reason)"
}

deploy_result_ok() {   # $1: ok (default) | noop
  DEPLOY_RESULT_DONE=1
  [[ "${1:-ok}" != "ok" ]] || phase1_flaky_report
  printf '[deploy:result %s]\n' "${1:-ok}"
}

# A green deploy whose Phase 1 re-ran flaky tests: loud, and one marker for the bot.
phase1_flaky_report() {
  (( ${#PHASE1_FLAKY[@]} )) || return 0
  deploy_warn_marker flaky_tests "flaky: ${PHASE1_FLAKY[*]}"
  printf '!! FLAKY TESTS — failed in the full Phase 1 run, PASSED when only they were run again:\n'
  printf '!!     %s\n' "${PHASE1_FLAKY[@]}"
  printf '!! The deploy went on. Fix them: such a test depends on timing or on the tests before it,\n'
  printf '!! and the next failure of it may be a real one (docs/deployment.md#flaky-tests-in-phase-1).\n\n'
}

# HY2_AUTH_BIND_TIMEOUT feeds bash arithmetic, where a non-number is an error and a
# leading zero means octal. It only tunes an informational check, so a bad value
# must not stop the deploy: say so once, up front, and use the default.
if ! [[ "$HY2_AUTH_BIND_TIMEOUT" =~ ^(0|[1-9][0-9]*)$ ]]; then
  warn "HY2_AUTH_BIND_TIMEOUT='${HY2_AUTH_BIND_TIMEOUT}' is not a whole number of seconds — using the default 20"
  HY2_AUTH_BIND_TIMEOUT=20
fi
# What an ALLOW_* knob covers (Stops above): a list that does not parse covers nothing, so a
# deploy that was given one stops here instead of guessing.
if [[ -n "$DRIFT_ACCEPTED" && ! "$DRIFT_ACCEPTED" =~ ^[a-z][a-z0-9_]{1,31}:[0-9a-f]{16}(,[a-z][a-z0-9_]{1,31}:[0-9a-f]{16}){0,31}$ ]]; then
  STOP="deploy_args" die "DRIFT_ACCEPTED is not a list of <code>:<16 hex> — nothing was changed"
fi
# The same for the stamp's lifetime (0 = never use a stamp).
if ! [[ "$PHASE1_STAMP_TTL" =~ ^(0|[1-9][0-9]{0,6})$ ]]; then
  warn "PHASE1_STAMP_TTL='${PHASE1_STAMP_TTL}' is not a whole number of seconds — using the default 7200"
  PHASE1_STAMP_TTL=7200
fi
# The test memory limit goes to systemd-run as MemoryMax= / MemorySwapMax=: a size in
# bytes, or with systemd's K/M/G/T. Anything else would fail the scope's probe and send
# the tests out unlimited — say so once, up front, and use the default instead.
if ! [[ "$PHASE1_TEST_MEMORY_MAX" =~ ^[1-9][0-9]{0,15}[KMGT]?$ ]]; then
  warn "PHASE1_TEST_MEMORY_MAX='${PHASE1_TEST_MEMORY_MAX}' is not a size (bytes, or with K/M/G/T) — using the default 640M"
  PHASE1_TEST_MEMORY_MAX=640M
fi
if ! [[ "$PHASE1_TEST_SWAP_MAX" =~ ^(0|[1-9][0-9]{0,15}[KMGT]?)$ ]]; then
  warn "PHASE1_TEST_SWAP_MAX='${PHASE1_TEST_SWAP_MAX}' is not a size (bytes, or with K/M/G/T) — using the default 512M"
  PHASE1_TEST_SWAP_MAX=512M
fi

# --------------------------------------------------------------------------- #
# Mutable state used by traps / rollback
# --------------------------------------------------------------------------- #
WT=""
STAGE=""
DB_CHECK_DIR=""   # db_migration_phase1's copy of the live database, while it exists
LOCK_FD=""
ARCHIVE=""
PREV_SHA=""
SCHEMA_BEFORE=""
SCHEMA_AFTER=""
SCHEMA_EXPECT=""
DEPLOY_START=""
INSTALLED_USER=""
INCOMING_USER=""
MODE=""
VENV_SNAPSHOT_DONE=0
PHASE="preflight"   # preflight | interim | armed | done
declare -a UNIT_SET=()
declare -a MANAGED_LIST=()   # only the names read from deploy/managed-units.list, in order
declare -a UNINSTALLED_UNITS=()   # "<unit>|<protocol>": left out of UNIT_SET, removed from the host
# Self-diagnostic allowlist for the running-but-not-watched detector ONLY.
# redeploy.sh launches deploy.sh DETACHED as a transient systemd unit via
# `systemd-run --unit="${DEPLOY_UNIT:-vpn-bot-deploy}"`, so while a deploy runs the
# host is genuinely running a `vpn-bot-deploy.service` — the deploy EXECUTOR, not a
# watched backend. It matches the /vpn/ filter in running_not_watched(), so without
# this allowlist every single run reports its own carrier unit as a rename/config
# gap. That is the deploy mechanism observing itself, never a real drift, so it is
# excluded from THAT detector only (UNIT_SET, the health check, the drift/absent
# scans and the protocol report are all untouched). systemd-run appends `.service`
# when the --unit name carries no unit-type suffix, and DEPLOY_UNIT is overridable,
# so membership is tested on the suffix-stripped name to cover both spellings.
declare -a DEPLOY_SELF_UNITS=(
  "vpn-bot-deploy.service"   # redeploy.sh default: systemd-run --unit=vpn-bot-deploy
)
# The same, by pattern: the setup wizard's transient units (docs/wizard.md). Its
# `update` mode runs redeploy.sh FROM `vpn-bot-wizard-<id>.service`, so that unit runs
# for the whole deploy — a carrier of the deploy, not a backend. Glob, because the run
# id is in the name; this detector only, like the list above.
DEPLOY_SELF_UNIT_GLOB="vpn-bot-wizard-*"
declare -A U_CLASS=() U_TARGET=() U_PRE_ACTIVE=() U_PRE_ENABLED=()
# Sidecar units — the other long-lived processes running THIS repo's code from
# their own systemd units (see the sidecar block further down). The list, each
# unit's pre-deploy ActiveState, and one report line per unit. Declared here so
# both reports stay set -u safe even if a run ends before the snapshot.
declare -a SIDECAR_UNITS=()
declare -A SIDECAR_PRE_ACTIVE=()
declare -a SIDECAR_REPORT=()
# The Hysteria2 auth sidecar's unit FILE (see "The hy2-auth unit" further down): one
# canonical name, the one the hosts have run since #222, for the repo file, the default
# of HYSTERIA2_AUTH_SERVICE_NAME (config/settings.py, .env.example) and this script.
HY2_AUTH_DEFAULT_NAME="vpnbot-hy2-auth"
HY2_AUTH_UNIT_SRC="deploy/vpnbot-hy2-auth.service"   # checkout-relative; installed verbatim
HY2_AUTH_UNIT_DST=""      # ${SYSTEMD_UNIT_DIR}/${HY2_AUTH_SERVICE_NAME_V}.service
HY2_AUTH_UNIT_STATE=""    # off | absent | synced | differs | symlink (hy2_auth_unit_phase1)
HY2_AUTH_UNIT_RESULT=""   # what Phase 2 did with it, for DEPLOY OK
PROC_DIR="${PROC_DIR:-/proc}"   # tests: where /proc/<pid>/limits is read
# The sidecars Phase 2 asked systemd to restart (restart_sidecar_units), in order: the
# rollback restarts exactly these again on PREV_SHA (rollback_restart_sidecars).
declare -a SIDECAR_RESTARTED=()
# wait_for_listen results; each caller reads them inside its own $(...).
LISTEN_MISSING=""
LISTEN_RETRIES=0
LISTEN_ELAPSED=0
# .env-derived facts, resolved once .env is readable (source of truth for backend
# unit names + modular-protocol gates). Declared here so the report is set -u safe.
LOG_DIR=""
declare -a drift=() absent=()
# Out-of-repo helper drift, scanned read-only in Phase 1 (against the origin/main
# worktree) and closed by Phase 2. Each entry: "<base>|<src>|<dst>|<state>".
declare -a helper_drift=()
# Host files (MANAGED_HOST_FILES). Phase 1: the scan rows, the unaccounted files and
# the conffile states, for the report. Phase 2: what was staged, what changed, and
# the pre-deploy state the rollback (host_files_rollback) puts back.
MH_SRC=""; MH_DST=""; MH_MODE=""; MH_OWNER=""; MH_CLASS=""; MH_ROLE=""; MH_OPTS=""
MH_SRCPATH=""; MH_STATE=""; MH_DETAIL=""; MH_LEGACY=""; MH_LEGACY_STATE=""
MH_CAND_DIR=""
declare -a MH_ROWS=() MH_UNACCOUNTED=() MH_CONFFILES=()
# Class pristine, filled once in Phase 1 (mh_pristine_prepare): dst -> the verified
# package default under MH_CAND_DIR, how it was obtained, or why it was not.
declare -A MH_PRISTINE_COPY=() MH_PRISTINE_HOW=() MH_PRISTINE_WHY=()
# Phase 1: the retired files under the sshd drop-in directory (the sshd -T proof
# builds the drop-in directory as Phase 2 will leave it).
declare -a MH_RETIRED_PRESENT=()
declare -A HOST_STAGED=()
declare -a HOST_STAGED_ORDER=()
declare -a MH_ENABLE_FAILED=()
declare -a MH_CHANGED=() MH_UNITS_TOUCHED=() MH_ENABLED_BY_US=() MH_SYSCTL_ORDER=() MH_CREATED_DIRS=()
declare -A MH_UNIT_PRE_ENABLED=() MH_UNIT_PRE_ACTIVE=() MH_SYSCTL_PRE=()
# The units Phase 2 restarted because their file changed (mh_restart_changed_units), in
# order: the rollback restarts them again on the restored file (host_files_rollback).
declare -a MH_RESTARTED=()
# Host invariants: the rows of the last scripts/vpn-bot-host-check run, its SUMMARY
# line, which phase ran it and its exit code (empty = not run).
declare -a HC_ROWS=()
HC_SUMMARY=""; HC_PHASE=""; HC_RC=""
MTPROXY_DROPIN_FOUND=""
# Modular-protocol matrix (parallel arrays): label, gate var, gate on (yes/no), unit.
declare -a PROTO_LABEL=() PROTO_GATE=() PROTO_ON=() PROTO_UNIT=()

# --------------------------------------------------------------------------- #
# EXIT cleanup (worktree, stage, venv-snapshot safety net)
# --------------------------------------------------------------------------- #
# The copy of the live database holds every key of it: it never outlives the run. Twice: a
# process of the check that a signal has not reached yet may still write into the directory.
db_check_remove() {
  if [[ -n "$DB_CHECK_DIR" && -d "$DB_CHECK_DIR" ]]; then
    rm -rf "$DB_CHECK_DIR" 2>/dev/null || { sleep 1; rm -rf "$DB_CHECK_DIR"; } \
      || warn "could not remove ${DB_CHECK_DIR} (a copy of the database) — the next deploy does"
  fi
  DB_CHECK_DIR=""
  return 0
}
cleanup() {
  local rc=$?
  set +e
  # A run that ends non-zero without a die/rollback (errexit in Phase 1, a signal)
  # still says why, for the readers of the result line.
  (( rc == 0 )) || deploy_result_failed >&2
  # Guard against a SIGKILL between `cp -a $VENV $VENV_PREV` and the pip install:
  # if the live venv vanished but the snapshot survived, put it back.
  if [[ ! -x "${VENV}/bin/python" && -x "${VENV_PREV}/bin/python" ]]; then
    warn "live venv missing; restoring from ${VENV_PREV}"
    rm -rf "$VENV" && mv "$VENV_PREV" "$VENV"
  fi
  [[ -n "$WT"    && -d "$WT"    ]] && git worktree remove --force "$WT" >/dev/null 2>&1
  git worktree prune >/dev/null 2>&1
  [[ -n "$STAGE" && -d "$STAGE" ]] && rm -rf "$STAGE"
  if [[ -n "${MH_CAND_DIR:-}" && -d "${MH_CAND_DIR:-}" ]]; then rm -rf "$MH_CAND_DIR"; fi
  if [[ -n "${PHASE1_TMP:-}" && -d "${PHASE1_TMP:-}" ]]; then rm -rf "$PHASE1_TMP"; fi
  db_check_remove
  # Always 0. A function called with an ERR trap set gets that trap back when it
  # returns, whatever it did to it inside — so a disarm() run from inside a function
  # (relay_phase2) leaves the rollback trap armed, and a non-zero return from this
  # EXIT handler would fire a rollback AFTER a successful deploy.
  return 0
}
trap cleanup EXIT

# --------------------------------------------------------------------------- #
# Two-phase failure trap
#   interim (bot stopped, nothing else changed): just start the bot again
#   armed   (mutation in progress):               full rollback()
# --------------------------------------------------------------------------- #
on_interim() {
  trap - ERR INT TERM HUP
  set +e
  warn "failure before the backup was verified — restarting vpn-bot (nothing else changed)"
  systemctl start "$BOT_UNIT"
  deploy_result_failed >&2
  exit 1
}
arm_interim()  { PHASE="interim"; trap 'on_interim' ERR INT TERM HUP; }
arm_rollback() { PHASE="armed";   trap 'rollback'   ERR INT TERM HUP; }
# NOTE: called as a function, disarm cannot clear the ERR trap for its caller (bash
# gives a function's caller back the ERR trap it had on entry when the function
# leaves it unset) — every call site clears it again inline, in its own frame.
disarm()       { PHASE="done";    trap - ERR INT TERM HUP; }
# Explicit assertion failure while armed -> route through rollback with a message.
# The relay role has its own rollback (relay_rollback: no bot, no DB); shared code
# such as install_out_of_repo_helpers reaches the right one through here.
rollback_now() {
  warn "$1"
  if [[ "${NODE_ROLE:-main}" == "relay" ]]; then relay_rollback; else rollback; fi
}

# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #
require_tools() {
  local t missing=()
  for t in "$@"; do command -v "$t" >/dev/null 2>&1 || missing+=("$t"); done
  [[ ${#missing[@]} -eq 0 ]] || STOP="tools_missing" die "missing required tools: ${missing[*]}"
}

# Free bytes on the filesystem holding $1.
fs_avail_bytes() { df -PB1 "$1" | awk 'NR==2 {print $4}'; }

sha256_of() { [[ -f "$1" ]] && sha256sum "$1" | awk '{print $1}' || echo "absent"; }

# Whether a unit exists, using LoadState — NOT `systemctl list-unit-files`, which
# does not list template *instances* (awg-quick@awg0, awg-quick@out-warp) even
# when they are loaded+active, and would silently drop them from the safety net.
# `systemctl show -p LoadState` reports `loaded` for template instances too.
unit_exists() { [[ "$(systemctl show -p LoadState --value "$1" 2>/dev/null)" == "loaded" ]]; }

# LoadState/ActiveState pair for reporting, e.g. "loaded/active" or "not-found/inactive".
unit_states() {
  local load act
  load="$(systemctl show -p LoadState  --value "$1" 2>/dev/null || true)"
  act="$(systemctl show -p ActiveState --value "$1" 2>/dev/null || true)"
  printf '%s/%s' "${load:-unknown}" "${act:-unknown}"
}

# --------------------------------------------------------------------------- #
# Protocols removed from the host (see UNINSTALL_MARKER_DIR)
# --------------------------------------------------------------------------- #
proto_uninstalled() { [[ -f "${UNINSTALL_MARKER_DIR}/$1" ]]; }

# The removed protocols, space-separated (empty when none).
uninstalled_protocols() {
  local p out=""
  for p in "${UNINSTALL_PROTOCOLS[@]}"; do proto_uninstalled "$p" && out+="${p} "; done
  printf '%s' "${out% }"
}

# The removed protocol a unit belongs to, or nothing. The names come from .env
# (resolve_backend_units), with the same defaults, so this works before it ran too.
# deploy/vpnbot-hy2-auth.service is the repo file of the unit the host runs as
# HYSTERIA2_AUTH_SERVICE_NAME; vpnbot-hy2-warp-mark.service is the Hysteria2 tagger.
unit_uninstalled_owner() {
  local u="$1" x h a
  x="${XRAY_SERVICE_NAME_V:-xray}"; h="${HY2_SERVICE_NAME_V:-hysteria-server}"
  a="${HY2_AUTH_SERVICE_NAME_V:-$HY2_AUTH_DEFAULT_NAME}"
  if proto_uninstalled xray && [[ "$u" == "${x}.service" || "$u" == "${x}@"*.service ]]; then printf xray; return 0; fi
  if proto_uninstalled awg && [[ "$u" == "awg-quick@${AWG_IFACE_V:-awg0}.service" ]]; then printf awg; return 0; fi
  if proto_uninstalled socks5 && [[ "$u" == "${SOCKS5_SERVICE_NAME_V:-danted}.service" ]]; then printf socks5; return 0; fi
  if proto_uninstalled mtproto && [[ "$u" == "${MTPROTO_SERVICE_NAME_V:-mtproxy}.service" ]]; then printf mtproto; return 0; fi
  if proto_uninstalled hysteria2 && [[ "$u" == "${h}.service" || "$u" == "${h}@"*.service || "$u" == "${a}.service" \
       || "$u" == "${HY2_AUTH_UNIT_SRC##*/}" || "$u" == "$HY2_MARK_UNIT" ]]; then
    printf hysteria2; return 0
  fi
  return 0
}

# The removed protocol an OUT_OF_REPO_HELPERS destination belongs to, or nothing.
helper_uninstalled_owner() {
  if [[ "$1" == /usr/local/sbin/vpnbot-hy2-warp-mark ]] && proto_uninstalled hysteria2; then printf hysteria2; fi
  if [[ "$1" == "$MTPROXY_WRAPPER_DST" ]] && proto_uninstalled mtproto; then printf mtproto; fi
  return 0
}

# MANAGED_HOST_FILES gate name -> uninstall marker name.
gate_protocol() {
  case "$1" in
    XRAY) printf xray ;; AWG) printf awg ;; SOCKS5) printf socks5 ;;
    MTPROTO) printf mtproto ;; HYSTERIA2) printf hysteria2 ;;
  esac
  return 0
}

# --------------------------------------------------------------------------- #
# Out-of-repo helper drift (see OUT_OF_REPO_HELPERS above)
# --------------------------------------------------------------------------- #
# Why an ABSENT absent-ok helper stays absent ($1 = its installed path): the
# <absent-reason> of its registry entry for this host's role, else a generic reason.
helper_absent_reason() {
  local entry dst role why
  for entry in "${OUT_OF_REPO_HELPERS[@]}"; do
    IFS='|' read -r _ dst _ role why <<< "$entry"
    [[ "$dst" == "$1" && "${role:-main}" == "${NODE_ROLE:-main}" ]] || continue
    if [[ -n "$why" ]]; then printf '%s' "$why"; return 0; fi
  done
  printf '%s' "the part of the system it belongs to is not deployed on this host"
}

# Scan each managed helper's installed copy against the tracked source under
# <root> (Phase 1 passes $WT = origin/main worktree; Phase 2 passes $APP_DIR =
# the advanced working tree). Prints one line per helper:
#   "<base>|<resolved-src>|<dst>|<state>|<policy>"  state ∈ absent | synced | drift
# For an absent-ok helper, ABSENT (no installed copy) means the piece it belongs to
# is not on this host (its entry's <absent-reason>: WARP not deployed, the relay not
# paired) — installing the helper alone would be pointless, so absent is NOT drift
# and is never "fixed" here. For a `required`
# helper absent IS actionable (a unit's Exec*= names it). Only a present-but-
# different copy is drift, under either policy.
scan_out_of_repo_helpers() {
  local root="${1%/}" entry src_rel dst policy role base src mode
  for entry in "${OUT_OF_REPO_HELPERS[@]}"; do
    # Read the fields positionally: the policy field is OPTIONAL and defaults to
    # absent-ok, so a two-field entry stays valid; the role field is OPTIONAL too
    # and defaults to main. Entries of another role are not this host's helpers.
    # The fifth field (<absent-reason>) is helper_absent_reason's, not this scan's.
    IFS='|' read -r src_rel dst policy role _ mode <<< "$entry"
    policy="${policy:-absent-ok}"
    # The mode field only when the entry sets one (install_out_of_repo_helpers: 0755).
    [[ "$mode" =~ ^0[0-7]{3}$ ]] && mode="|${mode}" || mode=""
    [[ "${role:-main}" == "${NODE_ROLE:-main}" ]] || continue
    base="$(basename "$dst")"
    src="${root}/${src_rel}"
    # The protocol it serves was removed from the host: neither drift nor absent.
    if [[ -n "$(helper_uninstalled_owner "$dst")" ]]; then
      printf '%s|%s|%s|uninstalled|%s%s\n' "$base" "$src" "$dst" "$policy" "$mode"; continue
    fi
    # Not in this checkout (a relay going back to a release older than the helper,
    # DEPLOY_ROLLBACK=1): nothing to install from — the installed copy stays.
    if [[ ! -e "$src" ]]; then
      printf '%s|%s|%s|nosource|%s%s\n' "$base" "$src" "$dst" "$policy" "$mode"; continue
    fi
    if   [[ ! -e "$dst" ]];    then printf '%s|%s|%s|absent|%s%s\n' "$base" "$src" "$dst" "$policy" "$mode"
    elif cmp -s "$src" "$dst"; then printf '%s|%s|%s|synced|%s%s\n' "$base" "$src" "$dst" "$policy" "$mode"
    else                            printf '%s|%s|%s|drift|%s%s\n'  "$base" "$src" "$dst" "$policy" "$mode"; fi
  done
}

# The installed path of every OUT_OF_REPO_HELPERS entry of this host's role, one per
# line (the relay deploy stages them all, so its rollback puts every helper back).
role_helper_dsts() {
  local entry dst role
  for entry in "${OUT_OF_REPO_HELPERS[@]}"; do
    IFS='|' read -r _ dst _ role _ <<< "$entry"
    [[ "${role:-main}" == "${NODE_ROLE:-main}" ]] && printf '%s\n' "$dst"
  done
  return 0
}

# Phase 2: close out-of-repo helper drift from the checkout. Reinstalls every
# drifted helper, restarts warp-routes ONLY when its helper actually changed AND
# it was active pre-deploy, then verifies no drift remains. Runs while traps are
# armed, so a failure routes through rollback_now (bot never left stopped).
install_out_of_repo_helpers() {
  local base src dst state policy mode changed=0 routes_changed=0 wrapper_changed=0 rescue_changed=0
  log "refreshing out-of-repo privileged helpers from the checkout (closes helper drift)"
  # Process substitution (not a pipe) keeps the loop in this shell so changed /
  # routes_changed survive it.
  while IFS='|' read -r base src dst state policy mode; do
    [[ -n "$base" ]] || continue
    policy="${policy:-absent-ok}"
    mode="${mode:-0755}"
    case "$state" in
      absent)
        if [[ "$policy" == "required" ]]; then
          # A unit names this helper in Exec*=, so an absent copy is not "subsystem
          # not deployed" — it is a unit that would fail 203/EXEC. Install it.
          log "  ${base}: required helper missing on this host — installing"
          mh_install_atomic "$src" "$dst" "$mode" root:root \
            || rollback_now "failed to install required helper ${base} from ${src} to ${dst}"
          changed=1
        else
          log "  ${base}: not installed on this host ($(helper_absent_reason "$dst")) — leaving absent"
        fi
        ;;
      synced) log "  ${base}: already in sync with the checkout" ;;
      uninstalled) log "  ${base}: its protocol was removed from this host (uninstall marker) — left as it is" ;;
      nosource) log "  ${base}: not in this checkout (an older release) — the installed copy is left as it is" ;;
      drift)
        log "  ${base}: installed copy drifted from the checkout — reinstalling"
        mh_install_atomic "$src" "$dst" "$mode" root:root \
          || rollback_now "failed to install ${base} from ${src} to ${dst}"
        changed=1
        [[ "$dst" == "$WARP_ROUTES_HELPER" ]] && routes_changed=1
        [[ "$dst" == "$MTPROXY_WRAPPER_DST" ]] && wrapper_changed=1
        [[ "$dst" == "$RESCUE_HELPER" ]] && rescue_changed=1
        ;;
    esac
  done < <(scan_out_of_repo_helpers "$APP_DIR")

  # The routes helper is the code warp-routes.service executes; a fresh binary
  # only takes effect on restart. Restart ONLY when it changed AND the unit was
  # active before this deploy — restarting a unit an operator had deliberately
  # stopped would re-activate WARP they took down (mirrors rollback()'s policy).
  if [[ "$routes_changed" == "1" ]]; then
    local pre="${U_PRE_ACTIVE[$WARP_ROUTES_UNIT]:-}"
    if [[ "$pre" == "active" ]]; then
      log "  ${WARP_ROUTES_UNIT} was active pre-deploy — daemon-reload + restart to load the fresh helper"
      systemctl daemon-reload
      # The restart runs the helper's counter self-check (#242). With an idle
      # client the data-plane probe SKIPS and the helper still exits 0, so a skip
      # can never fail this restart — we deliberately do NOT fail the deploy on a
      # skipped data-plane check. A non-zero exit here is a REAL routing failure.
      # The rollback restores the old helper and restarts the unit again (MH_RESTARTED).
      MH_RESTARTED+=("$WARP_ROUTES_UNIT")
      systemctl restart "$WARP_ROUTES_UNIT" \
        || rollback_now "${WARP_ROUTES_UNIT} restart failed after the helper refresh (real routing failure — an idle-client data-plane SKIP would have exited 0)"
    else
      warn "  ${WARP_ROUTES_UNIT} pre-state=${pre:-<none>} (not active) — fresh helper installed but NOT restarted (respecting operator intent)"
    fi
  fi

  # The MTProxy wrapper is mtproxy's ExecStart=: a new copy runs from the next start.
  # Restart mtproxy only when the wrapper changed AND mtproxy was active before the
  # deploy (an operator who stopped it keeps it stopped); the rollback restores the old
  # wrapper and restarts it again (MH_RESTARTED).
  if [[ "$wrapper_changed" == "1" ]]; then
    local mt_unit="${MTPROTO_SERVICE_NAME_V:-mtproxy}.service" mt_pre mt_post
    mt_pre="${U_PRE_ACTIVE[$mt_unit]:-$(systemctl is-active "$mt_unit" 2>/dev/null || true)}"
    if [[ "$mt_pre" == "active" ]]; then
      log "  ${mt_unit} was active pre-deploy — restarting it on the new wrapper"
      MH_RESTARTED+=("$mt_unit")
      systemctl restart "$mt_unit" || true
      mt_post="$(wait_unit_active "$mt_unit" "$SIDECAR_ACTIVE_WAIT")" \
        || rollback_now "${mt_unit} did not come back on the new ${MTPROXY_WRAPPER_DST}: active before, ${mt_post} after ${SIDECAR_ACTIVE_WAIT}s"
    else
      log "  ${mt_unit} pre-state=${mt_pre:-<none>} (not active) — new wrapper installed, not started (it runs from the next start)"
    fi
  fi

  # The rescue bot runs its program until it is restarted. Only where it runs; a failure is a
  # warning: a rescue bot that does not start is no reason to roll the main bot back.
  if [[ "$rescue_changed" == "1" && "$(systemctl is-active "$RESCUE_UNIT" 2>/dev/null || true)" == "active" ]]; then
    log "  ${RESCUE_UNIT} is active — restarting it on its new program"
    MH_RESTARTED+=("$RESCUE_UNIT")
    systemctl restart "$RESCUE_UNIT" || warn "  ${RESCUE_UNIT} did not restart on its new program — «🛟» in the bot shows its state"
  fi

  # The Hysteria2 fwmark helper is executed by an idempotent oneshot
  # (vpnbot-hy2-warp-mark.service). Unlike warp-routes, its effective input can go
  # stale WITHOUT the helper file changing: the --sport exemption is derived from
  # HYSTERIA2_PORT (in .env, NOT git), so PR-B flips the port while the helper text
  # stays byte-identical and the "helper changed" trigger above would miss it,
  # leaving the RETURN rule pinned to the old port. So re-apply the oneshot whenever
  # it was active pre-deploy — NOT gated on a file change — to re-derive the
  # exemption from the current HYSTERIA2_PORT. The unit is idempotent, so on an
  # unchanged port this is a no-op (first exercised live in PR-A at 15650). Skip
  # when it was not active pre-deploy, mirroring the warp-routes operator-intent
  # policy. No daemon-reload: the unit file is unchanged; only ExecStart re-runs.
  # Main role only: a relay host has no Hysteria2 and no fwmark unit, and its scan
  # above only ever saw its own role's helpers.
  local hy2_pre="${U_PRE_ACTIVE[$HY2_MARK_UNIT]:-}"
  if [[ "${NODE_ROLE:-main}" != "main" ]]; then
    :
  elif [[ -n "$(unit_uninstalled_owner "$HY2_MARK_UNIT")" ]]; then
    log "  ${HY2_MARK_UNIT}: Hysteria2 was removed from this host (uninstall marker) — not re-applied"
  elif [[ "$hy2_pre" == "active" ]]; then
    log "  ${HY2_MARK_UNIT} was active pre-deploy — re-applying to sync the --sport exemption with the current HYSTERIA2_PORT"
    systemctl restart "$HY2_MARK_UNIT" \
      || rollback_now "${HY2_MARK_UNIT} re-apply failed (fwmark --sport exemption may be stale for the current HYSTERIA2_PORT)"
  else
    log "  ${HY2_MARK_UNIT} pre-state=${hy2_pre:-<none>} (not active) — not re-applied (respecting operator intent)"
  fi

  # EXPLICIT EXCEPTION — the WARP split layer and warp-failsafe are refreshed on
  # disk (above) but are NEVER re-applied here, and that asymmetry with
  # warp-routes / vpnbot-hy2-warp-mark is deliberate, not an oversight:
  #
  #   vpn-bot-warp-split{,-state,-apply}: the split ON/OFF state belongs to the
  #     OPERATOR, carried by the root-owned marker /etc/vpn-bot/warp-split.disabled
  #     and the saved warp-split.list — neither of which lives in git. Restarting
  #     vpn-bot-warp-split.service would reconcile table T right now, on the
  #     deploy's schedule rather than the operator's, and the -state helper's
  #     on/off/restart verbs are the only sanctioned way to move that state. This
  #     is the same operator-intent policy already applied to the two units above
  #     (both are gated on a was-active pre-state precisely so a deploy never
  #     re-activates what an operator took down); for the split layer the intent
  #     signal is the marker, not the unit's pre-state, so the correct expression
  #     of that same policy is to touch nothing at all.
  #   warp-failsafe: a boot watchdog (warp-failsafe.timer, 75 s after the boot) that
  #     tears WARP routing down if the HOST's own egress ended up inside the
  #     tunnel. Re-running it mid-deploy would judge a host whose routing the
  #     deploy may be changing, and could revert live WARP routing.
  #
  # Both take effect on the next boot / next operator action, which is exactly
  # when their input is meaningful. If you are adding a helper here and reaching
  # for a restart "because the others have one", check first whether its state is
  # git-derived (restart) or operator-derived (leave it).

  # Verify: after the install no managed helper may still be in drift, and no
  # `required` helper may still be absent. This is the hard gate the task requires —
  # the repo copy and the installed copy MUST match.
  local bad=()
  while IFS='|' read -r base src dst state policy _; do
    [[ "$state" == "drift" ]] && bad+=("${base} (drift)")
    [[ "$state" == "absent" && "${policy:-absent-ok}" == "required" ]] && bad+=("${base} (still absent)")
  done < <(scan_out_of_repo_helpers "$APP_DIR")
  [[ ${#bad[@]} -eq 0 ]] || rollback_now "out-of-repo helper drift NOT closed after install: ${bad[*]}"

  if [[ "$changed" == "1" ]]; then
    log "out-of-repo helpers now match the checkout (drift closed)"
  else
    log "out-of-repo helpers already matched the checkout (no drift to close)"
  fi
}

# --------------------------------------------------------------------------- #
# Host state as code — MANAGED_HOST_FILES (see the registry above)
# --------------------------------------------------------------------------- #
# Split one registry entry into MH_SRC MH_DST MH_MODE MH_OWNER MH_CLASS MH_ROLE
# MH_OPTS (globals, so the callers' loops stay readable). Role defaults to main.
mh_parse() {
  IFS='|' read -r MH_SRC MH_DST MH_MODE MH_OWNER MH_CLASS MH_ROLE MH_OPTS <<< "$1"
  MH_ROLE="${MH_ROLE:-main}"
}

# Value of key $2 in an opts string $1 ("k=v;k2=v2"); empty when absent.
mh_opt() {
  local kv
  local -a parts=()
  IFS=';' read -r -a parts <<< "$1"
  for kv in "${parts[@]}"; do
    if [[ "${kv%%=*}" == "$2" ]]; then printf '%s' "${kv#*=}"; return 0; fi
  done
  return 0
}

# 0 when the entry's gates are open on this host: opts when=<path> needs <path> to
# exist, opts gate=<PROTO> needs <PROTO>_ON=yes as resolve_backend_units derived it
# from .env. No gate = open. An unknown gate name reads as closed (and the test
# suite rejects it).
mh_gate_open() {
  local gate var when proto
  when="$(mh_opt "$1" when)"
  if [[ -n "$when" && ! -e "$when" ]]; then return 1; fi
  gate="$(mh_opt "$1" gate)"
  [[ -n "$gate" ]] || return 0
  # A protocol removed from the host keeps its gate shut whatever .env still says.
  proto="$(gate_protocol "$gate")"
  if [[ -n "$proto" ]] && proto_uninstalled "$proto"; then return 1; fi
  var="${gate}_ON"
  [[ "${!var:-no}" == "yes" ]]
}

# The unit a /etc/systemd/system/<unit>.d/<file> drop-in belongs to, or nothing for
# anything else (a type-wide "service.d" included).
dropin_unit() {
  local d
  d="$(basename "$(dirname "$1")")"
  [[ "$d" == ?*.?*.d ]] || return 0
  printf '%s' "${d%.d}"
}

# The unit the protocol of gate $1 is configured to run as (*_SERVICE_NAME in .env), or
# nothing for a gate that is not a protocol with a unit of its own.
mh_gate_unit() {
  case "$1" in
    MTPROTO)   printf '%s' "${MTPROTO_SERVICE_NAME_V:-mtproxy}.service" ;;
    SOCKS5)    printf '%s' "${SOCKS5_SERVICE_NAME_V:-danted}.service" ;;
    HYSTERIA2) printf '%s' "${HY2_SERVICE_NAME_V:-hysteria-server}.service" ;;
  esac
}

# A gated drop-in must sit next to the unit its protocol is configured to run as, or it
# would configure a unit that does not exist.
mh_gate_unit_ok() {
  local unit want
  unit="$(dropin_unit "$2")"
  [[ -n "$unit" ]] || return 0
  want="$(mh_gate_unit "$(mh_opt "$1" gate)")"
  [[ -z "$want" || "$unit" == "$want" ]]
}

# Content matches, but do mode and owner? $1 path, $2 mode (0644), $3 owner:group.
mh_meta_matches() {
  local have_mode have_owner
  have_mode="$(stat -c '%a' "$1" 2>/dev/null || true)"
  have_owner="$(stat -c '%U:%G' "$1" 2>/dev/null || true)"
  [[ "$have_mode" =~ ^[0-7]+$ && "$2" =~ ^[0-7]+$ ]] || return 1
  [[ "$have_owner" == "$3" ]] || return 1
  (( 8#$have_mode == 8#$2 ))
}

# State of the entry mh_parse just read, against the source under <root>. Sets
# MH_SRCPATH MH_STATE MH_DETAIL MH_LEGACY MH_LEGACY_STATE:
#   absent        not on the host -> Phase 2 installs it
#   synced        content, mode and owner match the checkout -> nothing to do
#   drift         content differs -> Phase 2 reinstalls (class ssh: ALLOW_SSH_CHANGE=1 only)
#   meta          content matches, mode/owner do not -> Phase 2 fixes mode/owner only
#   rename        only the legacy name is there (or both), byte-identical -> renamed
#   legacy-drift  a legacy name with DIFFERENT content -> Phase 1 stops
#   present       class absent: the retired file is still there -> Phase 2 removes it
#   gone          class absent: already gone -> nothing to do
#   gated-off     the protocol gate is closed on this host -> not looked at at all
#   gate-unit-mismatch  gated drop-in for a unit .env does not name -> Phase 1 stops
#   cannot-restore  class pristine: no verified package default (mh_pristine_prepare
#                 says why) -> WARN, the file is left alone, the deploy goes on
#   cannot-apply  class danted: no candidate, or danted refuses it (MH_DETAIL says why)
#                 -> WARN, the file is left alone, the deploy goes on
#   masked        class masked: <dst> is the /dev/null symlink -> nothing to do
#   unmasked      class masked: nothing at <dst> -> Phase 2 masks the unit
#   mask-conflict class masked: something else sits at <dst> -> Phase 1 stops
# Class pristine compares against the verified copy mh_pristine_prepare left in
# MH_CAND_DIR — the same copy in Phase 1 and Phase 2 (one process); <root> is unused.
mh_entry_state() {
  local root="${1%/}"
  MH_SRCPATH="-"; MH_STATE=""; MH_DETAIL=""; MH_LEGACY=""; MH_LEGACY_STATE=""
  if [[ "$MH_CLASS" == "absent" ]]; then
    if [[ -e "$MH_DST" || -L "$MH_DST" ]]; then MH_STATE="present"; else MH_STATE="gone"; fi
    return 0
  fi
  if [[ "$MH_CLASS" == "masked" ]]; then
    mh_mask_state "$MH_DST"
    return 0
  fi
  if [[ "$MH_CLASS" == "pristine" ]]; then
    MH_SRCPATH="${MH_PRISTINE_COPY[$MH_DST]:-}"
    if [[ -z "$MH_SRCPATH" || ! -f "$MH_SRCPATH" ]]; then
      MH_SRCPATH="-"; MH_STATE="cannot-restore"
      MH_DETAIL="cannot restore: ${MH_PRISTINE_WHY[$MH_DST]:-the package default was not obtained (Phase 1 did not prepare it)}"
      return 0
    fi
  elif [[ "$(mh_opt "$MH_OPTS" render)" == "ssh-port" ]]; then
    if ! MH_SRCPATH="$(mh_render_src "$root" "$MH_SRC" "$SSH_PLAN_LISTEN")"; then
      MH_SRCPATH="-"; MH_STATE="cannot-render"
      MH_DETAIL="no SSH port plan to render ${MH_SRC} from (SSH PORT above) — left as it is"
      return 0
    fi
  elif [[ "$(mh_opt "$MH_OPTS" render)" == "reboot-offset" ]]; then
    if ! MH_SRCPATH="$(mh_render_reboot_offset "$root" "$MH_SRC")"; then
      MH_SRCPATH="-"; MH_STATE="cannot-render"
      MH_DETAIL="${REBOOT_HELPER_REL} refused ${REBOOT_OFFSET_KEY} in ${ENV_FILE} (the line above: minutes after 01:00 UTC, 0..360) — left as it is"
      return 0
    fi
  elif [[ "$(mh_opt "$MH_OPTS" render)" == "service-env" ]] && mh_gate_open "$MH_OPTS"; then
    if ! MH_SRCPATH="$(mh_render_service_env "$root" "$MH_SRC")"; then
      MH_SRCPATH="-"; MH_STATE="cannot-render"
      MH_DETAIL="deploy/service-env.py refused ${MH_SRC} or ${ENV_FILE} (the line above) — left as it is"
      return 0
    fi
  elif [[ "$(mh_opt "$MH_OPTS" render)" == "danted" ]] && mh_gate_open "$MH_OPTS"; then
    if ! MH_SRCPATH="$(mh_render_danted "$root" "$MH_SRC" "$MH_DST")"; then
      MH_DETAIL="$MH_SRCPATH"; MH_SRCPATH="-"; MH_STATE="cannot-apply"
      return 0
    fi
  else
    MH_SRCPATH="${root}/${MH_SRC}"
  fi
  if ! mh_gate_open "$MH_OPTS"; then
    MH_STATE="gated-off"
    if [[ -n "$(mh_opt "$MH_OPTS" when)" && ! -e "$(mh_opt "$MH_OPTS" when)" ]]; then
      MH_DETAIL="$(mh_opt "$MH_OPTS" when) is absent on this host"
    elif [[ "$(mh_opt "$MH_OPTS" gate)" == "PERSONAL_KEY" ]]; then
      MH_DETAIL="root's authorized_keys has no personal key (only command= lines: the agent's, the jump key) — key-only login would lock the operator out; not installed until one is added"
    elif [[ -n "$(gate_protocol "$(mh_opt "$MH_OPTS" gate)")" ]] \
         && proto_uninstalled "$(gate_protocol "$(mh_opt "$MH_OPTS" gate)")"; then
      MH_DETAIL="$(gate_protocol "$(mh_opt "$MH_OPTS" gate)") was removed from this host (${UNINSTALL_MARKER_DIR}/$(gate_protocol "$(mh_opt "$MH_OPTS" gate)"))"
    else
      MH_DETAIL="$(mh_opt "$MH_OPTS" gate)_ENABLED is off on this host"
    fi
    return 0
  fi
  if ! mh_gate_unit_ok "$MH_OPTS" "$MH_DST"; then
    MH_STATE="gate-unit-mismatch"
    MH_DETAIL="drop-in for $(dropin_unit "$MH_DST"), but .env runs $(mh_opt "$MH_OPTS" gate) as another unit"
    return 0
  fi
  if [[ ! -e "$MH_DST" ]]; then
    MH_STATE="absent"
  elif ! cmp -s "$MH_SRCPATH" "$MH_DST"; then
    MH_STATE="drift"
  elif ! mh_meta_matches "$MH_DST" "$MH_MODE" "$MH_OWNER"; then
    MH_STATE="meta"
    MH_DETAIL="host has $(stat -c '0%a %U:%G' "$MH_DST" 2>/dev/null || echo '?'), repo wants ${MH_MODE} ${MH_OWNER}"
  else
    MH_STATE="synced"
  fi
  if [[ "$MH_CLASS" == "pristine" && -z "$MH_DETAIL" ]]; then
    MH_DETAIL="package default: ${MH_PRISTINE_HOW[$MH_DST]:-verified}"
  fi
  if [[ "$(mh_opt "$MH_OPTS" render)" == "ssh-port" && -z "$MH_DETAIL" ]]; then
    MH_DETAIL="rendered from SSH_PORT for port(s) ${SSH_PLAN_LISTEN}"
    if [[ -n "${MH_SSH_STEP[$MH_DST]:-}" ]]; then
      MH_DETAIL+=" — a migration step from ${SSH_PLAN_CURRENT} (no ALLOW_SSH_CHANGE needed)"
    fi
  fi
  if [[ "$MH_STATE" == "drift" && "${MH_SSH_STEP[$MH_DST]:-}" == "comments" && -z "$MH_DETAIL" ]]; then
    MH_DETAIL="only comment lines differ — no sshd setting changes (no ALLOW_SSH_CHANGE needed)"
  fi
  MH_LEGACY="$(mh_opt "$MH_OPTS" legacy)"
  if [[ -n "$MH_LEGACY" ]] && [[ -e "$MH_LEGACY" || -L "$MH_LEGACY" ]]; then
    if cmp -s "$MH_SRCPATH" "$MH_LEGACY"; then
      MH_LEGACY_STATE="equal"
      if [[ "$MH_STATE" == "absent" || "$MH_STATE" == "synced" ]]; then MH_STATE="rename"; fi
    else
      MH_LEGACY_STATE="differs"
      MH_STATE="legacy-drift"
    fi
    MH_DETAIL="legacy name ${MH_LEGACY} on the host (${MH_LEGACY_STATE} to the repo)"
  fi
  return 0
}

# Class masked: the state of <dst> (MH_STATE/MH_DETAIL). The mask is the symlink
# `systemctl mask` writes, <dst> -> /dev/null; nothing there = still to be masked;
# anything else = a conflict a human resolves (an admin's unit file in /etc wins over
# the package's — the deploy will not replace it with a mask).
mh_mask_state() {
  local dst="$1" unit en act
  unit="$(basename "$dst")"
  if [[ -L "$dst" && "$(readlink "$dst")" == /dev/null ]]; then
    MH_STATE="masked"; MH_DETAIL="${unit} -> /dev/null"
  elif [[ -e "$dst" || -L "$dst" ]]; then
    MH_STATE="mask-conflict"
    if [[ -L "$dst" ]]; then
      MH_DETAIL="${dst} is a symlink to $(readlink "$dst"), not the mask (/dev/null) — remove it or drop the entry"
    else
      MH_DETAIL="${dst} is a unit file of its own, not the mask (a symlink to /dev/null) — remove it or drop the entry"
    fi
  else
    MH_STATE="unmasked"
    # is-enabled prints "disabled"/"static" with a non-zero exit, and nothing at all for
    # a unit that is not installed: read the output, never the exit code.
    en="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
    act="$(systemctl is-active "$unit" 2>/dev/null || true)"
    MH_DETAIL="${unit} is ${en:-not installed}/${act:-inactive} now"
  fi
}

# One line per entry of this host's role, against the sources under <root>:
#   "<dst>|<src>|<class>|<state>|<mode>|<owner>|<detail>"
scan_managed_host_files() {
  local entry
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" ]] || continue
    mh_entry_state "$1"
    printf '%s|%s|%s|%s|%s|%s|%s\n' "$MH_DST" "$MH_SRCPATH" "$MH_CLASS" "$MH_STATE" \
      "$MH_MODE" "$MH_OWNER" "$MH_DETAIL"
  done
}

# Every path Phase 2 may create, change or remove for this role: the dst (and legacy
# name) of each entry whose gate is open, and every retired file. Staged before the
# first mutation so the rollback can put each one back.
managed_host_stage_paths() {
  local entry legacy
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" ]] || continue
    if [[ "$MH_CLASS" != "absent" ]] && ! mh_gate_open "$MH_OPTS"; then continue; fi
    printf '%s\n' "$MH_DST"
    legacy="$(mh_opt "$MH_OPTS" legacy)"
    if [[ -n "$legacy" ]]; then printf '%s\n' "$legacy"; fi
  done
}

# Under DEPLOY_SELFTEST=1 a host-file writer may only touch paths below
# MH_SELFTEST_ROOT (see its definition): the suites run as root on production hosts.
mh_selftest_fence() {
  [[ "${DEPLOY_SELFTEST:-0}" == "1" ]] || return 0
  if [[ -z "$MH_SELFTEST_ROOT" || "$1" != "${MH_SELFTEST_ROOT%/}/"* ]]; then
    die "DEPLOY_SELFTEST: refusing to write ${1} — outside MH_SELFTEST_ROOT='${MH_SELFTEST_ROOT}' (override MANAGED_HOST_FILES in the test)"
  fi
}

# --- validators (Phase 1, on a candidate copy; never on the live file) -------------
# The same fatal patterns the vpn-bot.service verify uses; anything else is advisory.
SA_VERIFY_FATAL_RE='Unknown lvalue|Invalid|Failed to parse|not a valid'
# Keys a kernel module provides: absent until the module is loaded, which is not a
# fault in the file (nf_conntrack comes with the first conntrack rule, mptcp with
# first use). Such a missing key WARNs; any other missing key refuses the file.
SYSCTL_MODULE_KEY_RE='^net[./](netfilter|nf_conntrack_|mptcp)'

# The candidates live under one private directory, mirroring their destination
# paths: drop-ins with the same basename never collide, and a timer finds its
# service next to it when systemd-analyze verify loads it.
mh_candidate_dir_init() {
  if [[ -z "$MH_CAND_DIR" || ! -d "$MH_CAND_DIR" ]]; then MH_CAND_DIR="$(mktemp -d)"; fi
}

# Copy <src> to the candidate path for <dst> with the target mode; prints the path.
mh_candidate() {
  local cand="${MH_CAND_DIR}${2}"
  mkdir -p "$(dirname "$cand")" && cp "$1" "$cand" && chmod "$3" "$cand" || return 1
  printf '%s' "$cand"
}

# --- render=ssh-port: the two SSH port templates --------------------------------------
# The checkout's helper, through python3 -I (a noexec worktree cannot stop it). Phase 1
# copies the helper of the commit being deployed into MH_CAND_DIR; Phase 2 and both
# rollbacks use that copy (once the rollback has checked PREV_SHA out, the checkout may
# have none).
ssh_port_helper() {
  local repo="${1%/}" bin
  shift
  bin="${SSH_PORT_HELPER:-${repo}/${SSH_PORT_HELPER_REL}}"
  local -a args=(--env "$ENV_FILE" --repo "$repo" --role "${NODE_ROLE:-main}")
  if [[ -n "$SSH_PORT_ROOT" ]]; then args+=(--root "$SSH_PORT_ROOT"); fi
  python3 -I "$bin" "${args[@]}" "$@"
}

# <root>/<template> rendered for <ports> (comma-separated), under MH_CAND_DIR; prints the
# path. Rendered once per checkout root and port set. Fails without a port set.
mh_render_src() {
  local root="${1%/}" src="$2" ports="$3" out
  [[ -n "$ports" && -n "$MH_CAND_DIR" && -d "$MH_CAND_DIR" ]] || return 1
  out="${MH_CAND_DIR}/rendered/${ports}${root}/${src}"
  if [[ ! -f "$out" ]]; then
    mkdir -p "$(dirname "$out")" || return 1
    if ! ssh_port_helper "$root" render --template "${root}/${src}" --ports "$ports" > "$out"; then
      rm -f "$out"; return 1
    fi
  fi
  printf '%s' "$out"
}

# --- render=service-env: per-service environment files ------------------------------
# <root>/<src> (deploy/service-env/<name>.keys) applied to .env by <root>'s
# deploy/service-env.py, under MH_CAND_DIR; prints the path. One rendering per <root>
# and run: Phase 1 and Phase 2 compare and install the same bytes.
mh_render_service_env() {
  local root="${1%/}" src="$2" name out
  name="$(basename "$src" .keys)"
  mh_candidate_dir_init
  out="${MH_CAND_DIR}/service-env${root}/${name}.env"
  if [[ ! -f "$out" ]]; then
    mkdir -p "$(dirname "$out")" || return 1
    if ! python3 -I "${root}/deploy/service-env.py" render "$name" "${root}/${src}" "$ENV_FILE" > "$out"; then
      rm -f "$out"; return 1
    fi
  fi
  printf '%s' "$out"
}

# --- render=reboot-offset: the relay's slot of the scheduled reboot ----------------
# <root>/<src> (the timer's drop-in template) rendered by <root>'s scripts/vpn-relay-reboot
# from RELAY_REBOOT_OFFSET_MIN in .env, under MH_CAND_DIR; prints the path. One
# rendering per <root> and run, as for service-env. The agent's reboot-offset-set
# renders with the installed copy of the same helper: a slot the bot set reads synced.
REBOOT_HELPER_REL="scripts/vpn-relay-reboot"
REBOOT_OFFSET_KEY="RELAY_REBOOT_OFFSET_MIN"
mh_render_reboot_offset() {
  local root="${1%/}" src="$2" out
  mh_candidate_dir_init
  out="${MH_CAND_DIR}/reboot-offset${root}/$(basename "$src")"
  if [[ ! -f "$out" ]]; then
    mkdir -p "$(dirname "$out")" || return 1
    if ! python3 -I "${root}/${REBOOT_HELPER_REL}" render --template "${root}/${src}" --env "$ENV_FILE" > "$out"; then
      rm -f "$out"; return 1
    fi
  fi
  printf '%s' "$out"
}

# --- render=danted: the repo's region of the host's danted.conf ---------------------
# <dst> with the region of <root>/<src> put in (deploy/backend-config-sync.py
# render-danted), checked with danted itself, under MH_CAND_DIR; prints the path. On a
# refusal prints the reason, one line without "|" (it goes into a row), and returns 1.
# One rendering and one verdict per <root> and run, both kept in files: this runs in
# command substitutions, and the file it reads is the one Phase 2 replaces.
DANTED_CHECK_WAIT=20   # seconds `danted -V` gets
mh_render_danted() {
  local root="${1%/}" dir out why
  mh_candidate_dir_init
  dir="${MH_CAND_DIR}/danted${root}"; out="${dir}/danted.conf"
  if [[ ! -f "$out" && ! -f "${dir}/why" ]]; then
    mkdir -p "$dir" || { printf 'cannot create %s' "$dir"; return 1; }
    if ! why="$(python3 -I "${root}/deploy/backend-config-sync.py" render-danted \
                  --template "${root}/${2}" --config "$3" 2>&1 >"${out}.new")"; then
      why="${why##*$'\n'}"; why="${why#"[backend-config-sync] FAIL: "}"
      printf '%s' "${why:-deploy/backend-config-sync.py could not render ${3}}" > "${dir}/why"
    elif ! cmp -s "${out}.new" "$3" && ! why="$(mh_danted_refusal "${out}.new")"; then
      printf '%s' "$why" > "${dir}/why"
    else
      mv -f "${out}.new" "$out" || { printf 'cannot write %s' "$out"; return 1; }
    fi
  fi
  if [[ -f "${dir}/why" ]]; then tr '|\n' '/ ' < "${dir}/why"; return 1; fi
  printf '%s' "$out"
}

# Does danted read the candidate $1? 0 = yes; otherwise prints its reason in one line.
# It reads a copy whose log goes to stderr: with `logoutput: syslog` the reason would be
# in the journal only. -V also tries to bind `external:`, so a config that is right is
# refused while that address is not on the host (the WARP tunnel is down).
mh_danted_refusal() {
  local copy="${1}.check" text rc
  command -v danted >/dev/null 2>&1 || { printf 'there is no danted on this host to check the new rules with'; return 1; }
  { printf 'logoutput: stderr\n'; sed -E '/^[[:space:]]*logoutput[[:space:]]*:/d' "$1"; } > "$copy" \
    || { printf 'cannot write %s' "$copy"; return 1; }
  text="$(timeout "$DANTED_CHECK_WAIT" danted -V -f "$copy" 2>&1)" && return 0 || rc=$?
  # "Dec 30 12:00:00 (1767096000.1) danted[42]: error: ..." -> "error: ..."
  text="$(printf '%s\n' "$text" | sed -E 's/^.*danted\[[0-9]+\]: //' | awk '
    /^error: / && err == "" { err = $0 } NF { last = $0 } END { print (err != "" ? err : last) }')"
  printf 'danted -V refuses the file with the new rules (exit %s): %s' "$rc" "${text:-no reason given}"
  if [[ "$text" == *"cannot bind external address"* ]]; then
    printf ' — the address of external: is not on this host now (is its tunnel down?)'
  fi
  return 1
}

# The keys whose entries differ between the host copy and the candidate — Phase 1
# prints these instead of a diff: the file carries .env values (secrets among them).
mh_show_env_keys() {   # $1 host copy, $2 candidate
  local out
  out="$(python3 -I "${WT:-$APP_DIR}/deploy/service-env.py" keys-changed "$1" "$2" 2>&1 || true)"
  printf '%s\n' "${out:-(the generated header only)}" | sed 's/^/      key /'
}

# The template (checkout-relative src) of this role's render=ssh-port entry for <dst>.
mh_render_template_of() {
  local entry
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    if [[ "$MH_DST" == "$1" && "$MH_ROLE" == "${NODE_ROLE:-main}" && "$(mh_opt "$MH_OPTS" render)" == "ssh-port" ]]; then
      printf '%s' "$MH_SRC"; return 0
    fi
  done
  return 1
}

# Is the host copy of the render=ssh-port entry <dst> exactly the rendering of the ports
# ssh listens on NOW (SSH_PLAN_CURRENT)? Then a difference to the planned rendering is a
# migration step, not a hand edit. <root> = the checkout whose template is compared.
mh_ssh_port_step() {
  local root="$1" dst="$2" tpl now
  [[ -n "$SSH_PLAN_CURRENT" && -n "$SSH_PLAN_ACTION" && "$SSH_PLAN_ACTION" != "refused" ]] || return 1
  tpl="$(mh_render_template_of "$dst")" || return 1
  now="$(mh_render_src "$root" "$tpl" "$SSH_PLAN_CURRENT")" || return 1
  cmp -s "$now" "$dst"
}

# The keys of a sysctl.d file, one per line: comment lines dropped, a leading "-"
# (ignore-failure marker) stripped.
mh_sysctl_keys() {
  sed -n -e '/^[[:space:]]*[#;]/d' -e '/=/!d' -e 's/=.*$//' \
         -e 's/^[[:space:]]*-\{0,1\}[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/./p' "$1"
}

mh_validate_logrotate() {
  local out errs
  command -v logrotate >/dev/null 2>&1 || { echo "logrotate not found — cannot validate"; return 1; }
  out="$(logrotate -d "$1" 2>&1)" || true
  errs="$(printf '%s\n' "$out" | grep -E '^error' || true)"
  if [[ -n "$errs" ]]; then printf '%s\n' "$errs"; return 1; fi
  echo "logrotate -d: no errors"
}

mh_validate_sysctl() {
  local key path n=0
  local -a bad=()
  while IFS= read -r key; do
    n=$(( n + 1 ))
    if [[ "$key" == */* ]]; then path="${PROC_SYS}/${key}"; else path="${PROC_SYS}/${key//./\/}"; fi
    [[ -e "$path" ]] && continue
    if [[ "$key" =~ $SYSCTL_MODULE_KEY_RE ]]; then
      echo "WARN: ${key} is not under ${PROC_SYS} (its module is not loaded now) — set once the module is loaded"
    else
      bad+=("$key")
    fi
  done < <(mh_sysctl_keys "$1")
  if (( ${#bad[@]} > 0 )); then echo "unknown sysctl key(s), not under ${PROC_SYS}: ${bad[*]}"; return 1; fi
  if (( n == 0 )); then echo "no key = value line in the file"; return 1; fi
  echo "${n} key(s) checked against ${PROC_SYS}"
}

# Drop-ins, journald and networkd snippets cannot be verified on their own: require
# a [Section] header (the named one when $2 is set) and no setting before the first
# header — the two mistakes that make systemd ignore a file without a word.
mh_validate_section() {
  awk -v want="$2" '
    /^[[:space:]]*([#;]|$)/ { next }
    /^[[:space:]]*\[[A-Za-z]+\][[:space:]]*$/ {
      hdr++; s = $0; sub(/^[[:space:]]*\[/, "", s); sub(/\][[:space:]]*$/, "", s)
      if (s == want) found = 1
      next
    }
    { if (!hdr) { print "line " NR ": setting before any [Section] header: " $0; bad = 1 } }
    END {
      if (!hdr) { print "no [Section] header"; exit 1 }
      if (want != "" && !found) { print "no [" want "] section"; exit 1 }
      if (bad) exit 1
      print "section structure ok"
    }' "$1"
}

mh_validate_unit() {
  local out
  if [[ "$2" == */*.d/*.conf ]]; then mh_validate_section "$1" ""; return; fi
  if ! command -v systemd-analyze >/dev/null 2>&1; then
    echo "WARN: systemd-analyze not found — verify skipped (advisory)"; return 0
  fi
  out="$(systemd-analyze verify "$1" 2>&1)" || true
  if [[ -z "$out" ]]; then echo "systemd-analyze verify: clean"; return 0; fi
  # grep reads to EOF (output discarded): no SIGPIPE on the printf under pipefail.
  if printf '%s\n' "$out" | grep -iE "$SA_VERIFY_FATAL_RE" >/dev/null; then
    printf '%s\n' "$out"; return 1
  fi
  printf '%s\n' "$out" | sed 's/^/WARN: /'
}

# The hook runs through the interpreter its shebang names, so a noexec /tmp under
# the candidate cannot fail an otherwise valid hook.
mh_validate_hook() {
  local shebang out rc
  local -a interp=()
  IFS= read -r shebang < "$1" || true
  if [[ "$shebang" == '#!'* ]]; then read -r -a interp <<< "${shebang#\#!}"; fi
  out="$("${interp[@]}" "$1" --dry-run 2>&1)" && rc=0 || rc=$?
  printf '%s\n' "$out" | sed 's/^/  | /'
  if (( rc != 0 )); then echo "$(basename "$2") --dry-run exited ${rc}"; return 1; fi
  echo "--dry-run exited 0"
}

# Ports the ListenStream= lines of a socket unit leave in effect, read from the
# files given (or stdin) in order: an empty ListenStream= resets the list, as in
# systemd, so only what follows the last reset counts. "0.0.0.0:54321",
# "[::]:54321" and "54321" all give 54321.
ssh_listen_ports() {
  awk '
    /^[[:space:]]*[#;]/ { next }
    /^[[:space:]]*ListenStream[[:space:]]*=/ {
      v = $0; sub(/^[^=]*=[[:space:]]*/, "", v); sub(/[[:space:]]+$/, "", v)
      if (v == "") { n = 0; next }
      p = v; sub(/.*:/, "", p)
      if (p ~ /^[0-9]+$/) ports[++n] = p
    }
    END { for (i = 1; i <= n; i++) if (!seen[ports[i]]++) print ports[i] }' "$@"
}

# sshd -t on a private copy of sshd_config whose Include of the drop-in directory
# points at a copy of that directory with the candidate in it: the exact config sshd
# would load, tested without touching /etc/ssh.
mh_validate_ssh() {
  local cand="$1" dst="$2" dropdir t out rc
  if [[ "$dst" == *.socket.d/* ]]; then
    mh_validate_section "$cand" Socket || return 1
    out="$(ssh_listen_ports "$cand" | xargs)"
    [[ -n "$out" ]] || { echo "no ListenStream= with a port after the last reset"; return 1; }
    echo "ListenStream port(s): ${out}"
    return 0
  fi
  command -v sshd >/dev/null 2>&1 || { echo "sshd not found — cannot run sshd -t"; return 1; }
  sshd_privsep_dir
  dropdir="$(dirname "$dst")"
  if ! awk -v d="$dropdir" 'tolower($1) == "include" && index($0, d) { f = 1 } END { exit !f }' "$SSHD_CONFIG"; then
    echo "${SSHD_CONFIG} has no Include of ${dropdir} — the file would not take effect"; return 1
  fi
  t="$(mktemp -d)"
  mkdir -p "${t}/dropins"
  if [[ -d "$dropdir" ]]; then cp -a "${dropdir}/." "${t}/dropins/"; fi
  cp "$cand" "${t}/dropins/$(basename "$dst")"
  awk -v d="$dropdir" -v n="${t}/dropins" '
    tolower($1) == "include" {
      out = ""; s = $0
      while ((i = index(s, d)) > 0) { out = out substr(s, 1, i - 1) n; s = substr(s, i + length(d)) }
      $0 = out s
    }
    { print }' "$SSHD_CONFIG" > "${t}/sshd_config"
  out="$(sshd -t -f "${t}/sshd_config" 2>&1)" && rc=0 || rc=$?
  rm -rf "$t"
  if (( rc != 0 )); then printf '%s\n' "$out"; echo "sshd -t with the candidate exited ${rc}"; return 1; fi
  echo "sshd -t with the candidate: ok"
}

# --- class pristine: the package default ---------------------------------------------
md5_of() { md5sum "$1" 2>/dev/null | awk '{ print $1 }' || true; }

# The family a pristine destination belongs to — what proves that restoring it changes
# nothing effective, and what Phase 2 runs once it changed: ssh (the main sshd_config
# only), a systemd *.conf family, or sysctl. Nothing for any other path: Phase 1 refuses
# such an entry (there is no effect proof for it).
mh_pristine_family() {
  if [[ "$1" == "$SSHD_CONFIG" ]]; then echo ssh; return 0; fi
  if [[ "$1" =~ /etc/systemd/(journald|networkd|resolved|logind|timesyncd|system)\.conf$ ]]; then
    echo "${BASH_REMATCH[1]}"; return 0
  fi
  if [[ "$1" =~ /etc/sysctl\.(conf|d/[^/]+\.conf)$ ]]; then echo sysctl; fi
  return 0
}

mh_pristine_section() {
  case "$1" in
    journald) echo Journal ;; networkd) echo Network ;; resolved) echo Resolve ;;
    logind) echo Login ;; timesyncd) echo Time ;; system) echo Manager ;;
  esac
}

# dpkg:<package> — the conffile <dst> exactly as the INSTALLED version of <package>
# ships it, at <out>. The .deb comes from APT_ARCHIVES (an epoch's ":" is "%3a" in the
# file name), else `apt-get download <pkg>=<ver>` into MH_CAND_DIR; dpkg-deb
# --fsys-tarfile | tar -xO takes the one file out. Its md5 must be the one
# dpkg-query ${Conffiles} records for <dst>. A host copy that already has that md5 IS
# the package default: nothing is fetched. Sets MH_PRISTINE_COPY/HOW, or
# MH_PRISTINE_WHY for <dst>. Every read tolerates failure: the set -e of the deploy
# must never turn "cannot restore" into a dead Phase 1.
mh_pristine_from_dpkg() {
  local pkg="$1" dst="$2" out="$3" line status ver arch want have name deb from dl msg rc
  local -a bound=()
  command -v dpkg-query >/dev/null 2>&1 || { MH_PRISTINE_WHY["$dst"]="dpkg-query not found"; return 0; }
  # shellcheck disable=SC2016  # dpkg-query format strings, not shell expansions
  line="$(dpkg-query -W -f='${db:Status-Abbrev}|${Version}|${Architecture}\n' "$pkg" 2>/dev/null | awk 'NR == 1' || true)"
  IFS='|' read -r status ver arch <<< "$line"
  # The SECOND letter is the package state (i = installed); the first is only the
  # selection — a held package reads "hi", one marked for removal "ri".
  if [[ "${status:1:1}" != "i" || -z "$ver" || -z "$arch" ]]; then
    MH_PRISTINE_WHY["$dst"]="package ${pkg} is not installed (dpkg-query: '${status:-nothing}')"; return 0
  fi
  # shellcheck disable=SC2016
  want="$(dpkg-query -W -f='${Conffiles}\n' "$pkg" 2>/dev/null \
            | awk -v p="$dst" '$1 == p && $3 != "obsolete" && !f { print $2; f = 1 }' || true)"
  if [[ ! "$want" =~ ^[0-9a-f]{32}$ ]]; then
    MH_PRISTINE_WHY["$dst"]="${dst} is not a conffile of ${pkg} ${ver} (dpkg-query \${Conffiles})"; return 0
  fi
  if [[ -f "$dst" && "$(md5_of "$dst")" == "$want" ]]; then
    if cp "$dst" "$out"; then
      MH_PRISTINE_COPY["$dst"]="$out"
      MH_PRISTINE_HOW["$dst"]="${pkg} ${ver}: the host copy already is it (md5 ${want} = dpkg's)"
    else
      MH_PRISTINE_WHY["$dst"]="cannot copy ${dst} into ${out%/*}"
    fi
    return 0
  fi
  name="${pkg}_${ver//:/%3a}_${arch}.deb"
  if [[ -f "${APT_ARCHIVES}/${name}" ]]; then
    deb="${APT_ARCHIVES}/${name}"; from="${deb}"
  else
    command -v apt-get >/dev/null 2>&1 \
      || { MH_PRISTINE_WHY["$dst"]="${name} is not in ${APT_ARCHIVES} and apt-get is not found"; return 0; }
    dl="${MH_CAND_DIR}/pristine-apt"
    mkdir -p "$dl" || { MH_PRISTINE_WHY["$dst"]="cannot create ${dl}"; return 0; }
    if command -v timeout >/dev/null 2>&1; then bound=(timeout --kill-after=5 "$PRISTINE_DOWNLOAD_TIMEOUT"); fi
    msg="$(cd "$dl" && "${bound[@]}" apt-get download "${pkg}=${ver}" 2>&1)" && rc=0 || rc=$?
    if (( rc != 0 )) || [[ ! -f "${dl}/${name}" ]]; then
      msg="$(printf '%s\n' "$msg" | awk 'NF { l = $0 } END { print l }')"
      MH_PRISTINE_WHY["$dst"]="${pkg} ${ver} is neither in ${APT_ARCHIVES} nor downloadable (apt-get download exit ${rc}${msg:+: ${msg}})"
      return 0
    fi
    deb="${dl}/${name}"; from="apt-get download"
  fi
  command -v dpkg-deb >/dev/null 2>&1 || { MH_PRISTINE_WHY["$dst"]="dpkg-deb not found"; return 0; }
  # tar reads the whole stream (no --occurrence), so dpkg-deb never takes a SIGPIPE.
  msg="$( { dpkg-deb --fsys-tarfile "$deb" | tar -xO "./${dst#/}" > "$out"; } 2>&1 )" && rc=0 || rc=$?
  if (( rc != 0 )); then
    msg="$(printf '%s\n' "$msg" | awk 'NF { l = $0 } END { print l }')"
    MH_PRISTINE_WHY["$dst"]="cannot extract ./${dst#/} from ${name} (exit ${rc}${msg:+: ${msg}})"; return 0
  fi
  have="$(md5_of "$out")"
  if [[ "$have" != "$want" ]]; then
    MH_PRISTINE_WHY["$dst"]="${dst} in ${name} has md5 ${have:-?}, dpkg records ${want} for it"; return 0
  fi
  MH_PRISTINE_COPY["$dst"]="$out"
  MH_PRISTINE_HOW["$dst"]="${pkg} ${ver} from ${from} (md5 ${want} = dpkg's)"
}

# ucf:<template> — a file a package's maintainer script installs through ucf. The
# package default is the template the package ships; its md5 must be the one dpkg
# records for it (the owning package's md5sums), and ucf must register <dst> (a line
# in UCF_HASHFILE). ucf's own md5 for <dst> is what the maintainer script rendered
# from the template at install time — debconf answers included (openssh-server turns
# "PermitRootLogin yes" on when openssh-server/permit-root-login is false, which the
# provider image preseeds) — so it is reported, never restored.
mh_pristine_from_ucf() {
  local tpl="$1" dst="$2" out="$3" pkg sums want have reg
  [[ -f "$tpl" && -r "$tpl" ]] || { MH_PRISTINE_WHY["$dst"]="the template ${tpl} is not on this host"; return 0; }
  if ! command -v dpkg >/dev/null 2>&1 || ! command -v dpkg-query >/dev/null 2>&1; then
    MH_PRISTINE_WHY["$dst"]="dpkg / dpkg-query not found — the template cannot be verified"; return 0
  fi
  pkg="$(dpkg -S "$tpl" 2>/dev/null | awk -F': ' -v p="$tpl" '$1 !~ /^diversion/ && $2 == p && !f { print $1; f = 1 }' || true)"
  pkg="${pkg%%,*}"
  [[ -n "$pkg" ]] || { MH_PRISTINE_WHY["$dst"]="the template ${tpl} is not owned by a package (dpkg -S)"; return 0; }
  sums="$(dpkg-query --control-path "$pkg" md5sums 2>/dev/null || true)"
  if [[ -z "$sums" || ! -r "$sums" ]]; then
    MH_PRISTINE_WHY["$dst"]="${pkg} has no md5sums (dpkg-query --control-path ${pkg} md5sums)"; return 0
  fi
  want="$(awk -v p="${tpl#/}" '$2 == p && !f { print $1; f = 1 }' "$sums" || true)"
  if [[ ! "$want" =~ ^[0-9a-f]{32}$ ]]; then
    MH_PRISTINE_WHY["$dst"]="dpkg records no md5 for ${tpl} (${pkg} md5sums)"; return 0
  fi
  have="$(md5_of "$tpl")"
  if [[ "$have" != "$want" ]]; then
    MH_PRISTINE_WHY["$dst"]="the template ${tpl} has md5 ${have:-?}, dpkg records ${want} for it (${pkg}) — changed on this host"; return 0
  fi
  [[ -r "$UCF_HASHFILE" ]] || { MH_PRISTINE_WHY["$dst"]="${UCF_HASHFILE} is not readable — ucf does not manage ${dst} here"; return 0; }
  reg="$(awk -v p="$dst" '$2 == p && !f { print $1; f = 1 }' "$UCF_HASHFILE" || true)"
  [[ -n "$reg" ]] || { MH_PRISTINE_WHY["$dst"]="ucf does not register ${dst} (no line in ${UCF_HASHFILE})"; return 0; }
  cp "$tpl" "$out" || { MH_PRISTINE_WHY["$dst"]="cannot copy ${tpl} into ${out%/*}"; return 0; }
  MH_PRISTINE_COPY["$dst"]="$out"
  MH_PRISTINE_HOW["$dst"]="the ${pkg} template ${tpl} (md5 ${want} = dpkg's)"
  if [[ "$reg" != "$want" ]]; then
    MH_PRISTINE_HOW["$dst"]+="; ucf registered ${reg} for ${dst}: the template as the maintainer script rendered it at install (debconf answers) — not what is restored"
  fi
}

# Phase 1: obtain and verify the package default of every pristine entry of this role,
# once. Read-only on the host: the copies, and a .deb apt-get download fetches, land
# in the deploy's private work directory (MH_CAND_DIR) only.
mh_pristine_prepare() {
  local entry out
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" && "$MH_CLASS" == "pristine" ]] || continue
    [[ -z "${MH_PRISTINE_COPY[$MH_DST]+x}${MH_PRISTINE_WHY[$MH_DST]+x}" ]] || continue
    out="${MH_CAND_DIR}/pristine${MH_DST}"
    if ! mkdir -p "$(dirname "$out")"; then MH_PRISTINE_WHY["$MH_DST"]="cannot create $(dirname "$out")"; continue; fi
    case "$MH_SRC" in
      dpkg:?*) mh_pristine_from_dpkg "${MH_SRC#dpkg:}" "$MH_DST" "$out" ;;
      ucf:/?*) mh_pristine_from_ucf "${MH_SRC#ucf:}" "$MH_DST" "$out" ;;
      *)       MH_PRISTINE_WHY["$MH_DST"]="unknown source '${MH_SRC}' (want dpkg:<package> or ucf:<template>)" ;;
    esac
    if [[ -n "${MH_PRISTINE_WHY[$MH_DST]+x}" ]]; then rm -f "$out"; unset 'MH_PRISTINE_COPY[$MH_DST]'; fi
  done
}

# <file> with every Include of the drop-in directory (absolute, or relative to
# /etc/ssh) pointed at <dir>/sshd_config.d, to stdout. Other Includes are kept: they
# read the same live files on both sides of the proof.
mh_sshd_redirect() {
  local dropdir
  dropdir="$(dirname "$SSHD_CONFIG")/sshd_config.d"
  awk -v d="$dropdir" -v n="${2}/sshd_config.d" '
    tolower($1) == "include" {
      out = $1
      for (i = 2; i <= NF; i++) {
        a = $i; q = ""
        if (substr(a, 1, 1) == "\"") { q = "\""; a = substr(a, 2); sub(/"$/, "", a) }
        if (a == d || index(a, d "/") == 1) a = n substr(a, length(d) + 1)
        else if (index(a, "sshd_config.d/") == 1) a = n substr(a, length("sshd_config.d") + 1)
        out = out " " q a q
      }
      $0 = out
    }
    { print }' "$1"
}

mh_sshd_private_config() { mh_sshd_redirect "$1" "$2" > "${2}/sshd_config"; }

# A private sshd tree under <dir>: <config> as its sshd_config, and the drop-in
# directory as Phase 2 will leave it — the host's, plus the candidates Phase 2 installs
# there (they mirror their destination under MH_CAND_DIR), minus the retired files.
# The Includes of every copied drop-in are pointed at the private directory too, so a
# drop-in that names a retired file by its absolute path does not read the live one.
mh_sshd_private_tree() {
  local dropdir f
  dropdir="$(dirname "$SSHD_CONFIG")/sshd_config.d"
  rm -rf "$2" && mkdir -p "${2}/sshd_config.d" || return 1
  if [[ -d "$dropdir" ]]; then cp -a "${dropdir}/." "${2}/sshd_config.d/" || return 1; fi
  if [[ -d "${MH_CAND_DIR}${dropdir}" ]]; then cp -a "${MH_CAND_DIR}${dropdir}/." "${2}/sshd_config.d/" || return 1; fi
  for f in "${MH_RETIRED_PRESENT[@]}"; do
    if [[ "$f" == "${dropdir}/"* ]]; then rm -f "${2}/sshd_config.d/${f#"${dropdir}/"}"; fi
  done
  for f in "${2}/sshd_config.d"/*; do
    [[ -f "$f" ]] || continue
    mh_sshd_redirect "$f" "$2" > "${f}.redirected" && mv -f "${f}.redirected" "$f" || return 1
  done
  mh_sshd_private_config "$1" "$2"
}

# sshd -t / sshd -T refuse to run without sshd's privilege separation directory, which only
# ssh.service's RuntimeDirectory= creates: under socket activation (Ubuntu 24.04's ssh.socket)
# it is absent until the first ssh connection — a fresh VM, or a host rebooted and deployed
# from the bot («Обновить бота», «↩️ Откатить версию») before anybody logged in. Then every
# ssh candidate was «refused» («Missing privilege separation directory: /run/sshd»). Created as
# ssh.service would (root 0755, in the /run tmpfs); scripts/install.sh does the same. The
# selftest seam never creates it (its sshd is a stub).
sshd_privsep_dir() {
  case "${DEPLOY_SELFTEST:-0}" in 1) return 0 ;; esac
  [[ -d /run/sshd ]] || install -d -m 0755 /run/sshd 2>/dev/null || true
  return 0
}

# The effect proof of a pristine sshd_config: `sshd -T` on a private tree with the
# host's sshd_config and on one with the package default (the same drop-ins, as Phase
# 2 leaves them) must print byte for byte the same. This proof — not ALLOW_SSH_CHANGE —
# is what guards the access here. No sshd, a failing sshd -T or any difference: refused.
mh_pristine_sshd_proof() {
  local cand="$1" dst="$2" base="${MH_CAND_DIR}/sshd-T" side rc
  if [[ "$dst" != "$SSHD_CONFIG" ]]; then
    echo "class pristine covers the main sshd_config (${SSHD_CONFIG}) only, not ${dst}"; return 1
  fi
  command -v sshd >/dev/null 2>&1 || { echo "sshd not found — no proof that the restore leaves sshd's effective configuration unchanged"; return 1; }
  sshd_privsep_dir
  if ! mh_sshd_private_tree "$dst" "${base}/now" || ! mh_sshd_private_tree "$cand" "${base}/default"; then
    echo "cannot build the private sshd trees under ${base} — no proof"; return 1
  fi
  for side in now default; do
    sshd -T -f "${base}/${side}/sshd_config" > "${base}/${side}.T" 2> "${base}/${side}.err" && rc=0 || rc=$?
    if (( rc != 0 )); then
      awk 'NR <= 5' "${base}/${side}.err" "${base}/${side}.T"
      echo "sshd -T on $([[ "$side" == now ]] && echo "the host's sshd_config" || echo "the package default") exited ${rc} — no proof that the restore changes nothing"
      return 1
    fi
  done
  if ! cmp -s "${base}/now.T" "${base}/default.T"; then
    if command -v diff >/dev/null 2>&1; then
      diff -u --label "sshd -T now" --label "sshd -T with the package default" "${base}/now.T" "${base}/default.T" || true
    fi
    # grep reads to EOF (output discarded): no SIGPIPE on the diff under pipefail.
    if diff "${base}/now.T" "${base}/default.T" 2>/dev/null | grep -E '^[<>] (port|listenaddress) ' >/dev/null; then
      echo "the port lines differ: Port ACCUMULATES across files — a Port line in the host's sshd_config listens IN ADDITION to SSH_PORT (00-vpn-bot-port.conf), and restoring the package default would drop it from the fallback path. The SSH port is SSH_PORT in .env now (docs/host-state.md#the-ssh-port): set SSH_PORT to that port, or drop the line"
    fi
    echo "sshd -T differs with the package default (above) — the hand edit carries effective settings: move them into a repo drop-in first"
    return 1
  fi
  echo "sshd -T: byte-for-byte the same with the package default ($(awk 'END { print NR }' "${base}/now.T") lines) — the restore changes nothing effective"
}

# Phase 1 check of a pristine candidate (the verified package default). sshd: the
# sshd -T proof above. A systemd *.conf: its [Section]; the effect of every key is
# proven by the host check (--pristine) right after. Anything else has no proof.
mh_validate_pristine() {
  local fam
  fam="$(mh_pristine_family "$2")"
  case "$fam" in
    ssh) mh_pristine_sshd_proof "$1" "$2" ;;
    journald|networkd|resolved|logind|timesyncd|system)
      mh_validate_section "$1" "$(mh_pristine_section "$fam")" || return 1
      echo "the effect of every ${fam} key is proven by the host check (--pristine) below" ;;
    sysctl) echo "the effect of every sysctl key is proven by the host check (--pristine) below" ;;
    *) echo "no effect proof for ${2}: class pristine covers the main sshd_config, the systemd *.conf files and sysctl only"; return 1 ;;
  esac
}

# Validate one candidate. Prints its findings; "WARN: " lines are advisory.
# Returns 0 = installable, 1 = refused (Phase 1 stops, nothing changed).
mh_validate() {
  case "$1" in
    logrotate) mh_validate_logrotate "$2" ;;
    sysctl)    mh_validate_sysctl "$2" ;;
    unit)      mh_validate_unit "$2" "$3" ;;
    journald)  mh_validate_section "$2" Journal ;;
    networkd)  mh_validate_section "$2" Network ;;
    hook)      mh_validate_hook "$2" "$3" ;;
    ssh)       mh_validate_ssh "$2" "$3" ;;
    plain)     echo "plain file — installed verbatim, nothing to validate" ;;
    danted)    echo "danted -V reads it (checked with the rendering)" ;;
    resolved)  mh_validate_section "$2" Resolve ;;
    pristine)  mh_validate_pristine "$2" "$3" ;;
    *)         echo "unknown class '${1}'"; return 1 ;;
  esac
}

# --- the absent-class reference guard ---------------------------------------------
# Every line that still names a retired file ($1) or its basename, as
# "<file>:<line>:<text>": cron (system + every user crontab), units and their
# drop-ins in both unit directories, and the bot's .env. The other retired files
# ($2...) are not evidence — a timer naming its own service is about to go too.
absent_ref_hits() {
  local path="$1" base f e line skip
  shift
  local -a corpus=()
  base="$(basename "$path")"
  for f in "${ABSENT_REF_PATHS[@]}" "$ENV_FILE"; do
    if [[ -e "$f" ]]; then corpus+=("$f"); fi
  done
  (( ${#corpus[@]} > 0 )) || return 0
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    f="${line%%:*}"; skip=0
    for e in "$@"; do if [[ "$f" == "$e" ]]; then skip=1; fi; done
    (( skip )) || printf '%s\n' "$line"
  done < <(grep -rnsIF -e "$base" "${corpus[@]}" 2>/dev/null || true)
  return 0
}

mh_show_diff() {   # $1 host copy, $2 repo copy (or the package default: $3 = its label)
  local out
  command -v diff >/dev/null 2>&1 || { log "      (diff not available on this host)"; return 0; }
  out="$(diff -u --label "host: $1" --label "${3:-repo}: $2" "$1" "$2" 2>&1 || true)"
  printf '%s\n' "$out" | sed 's/^/      /'
}

# One phrase for Phase 1's «would install/update» line: what Phase 2 changes in <dst>
# (the whole diff is printed above it).
mh_short_diff() {   # $1 state, $2 host copy, $3 candidate
  local plus minus
  case "$1" in
    absent) printf 'new file, %s lines' "$(wc -l < "$3" 2>/dev/null | tr -d ' ')" ;;
    rename) printf 'renamed from its legacy name, same content' ;;
    drift)
      if command -v diff >/dev/null 2>&1; then
        read -r plus minus < <(diff -U0 -- "$2" "$3" 2>/dev/null \
          | awk 'NR > 2 && /^\+/ { p++ } NR > 2 && /^-/ { m++ } END { print p + 0, m + 0 }')
        printf '+%s -%s lines' "${plus:-0}" "${minus:-0}"
      else
        printf 'content differs'
      fi ;;
    *) printf '%s' "$1" ;;
  esac
}

mh_action_text() {   # $1 class, $2 state, $3 dst
  local verb="installs"
  [[ "$2" == "drift" ]] && verb="reinstalls (diff above)"
  case "$2" in
    synced)             echo "in sync" ;;
    gone)               echo "retired — already gone" ;;
    gated-off)          echo "not on this host (gate closed) — not installed, not checked" ;;
    present)            echo "retired — Phase 2 removes it (backed up first$([[ "$3" =~ \.(service|timer|socket|path)$ ]] && printf ', disable --now first'))" ;;
    meta)               echo "content in sync, mode/owner differ — Phase 2 fixes mode/owner only" ;;
    rename)             echo "byte-identical legacy name — Phase 2 renames it (daemon-reload, no restart)" ;;
    legacy-drift)       echo "legacy name with DIFFERENT content — reconcile by hand (Phase 1 stops)" ;;
    gate-unit-mismatch) echo "drop-in for a unit .env does not run — fix MANAGED_HOST_FILES (Phase 1 stops)" ;;
    cannot-restore)     echo "left exactly as it is (WARN, not fatal)" ;;
    cannot-apply)       echo "left exactly as it is (WARN, not fatal) — the next deploy tries again" ;;
    cannot-render)      echo "left exactly as it is (no SSH port plan — a real deploy stops in Phase 1)" ;;
    masked)             echo "masked — in sync" ;;
    unmasked)           echo "Phase 2 masks it (symlink to /dev/null, as systemctl mask), daemon-reload, stops it if it runs" ;;
    mask-conflict)      echo "something else sits where the mask goes — resolve by hand (a real deploy stops in Phase 1)" ;;
    absent|drift)
      case "$1" in
        pristine)
          case "$(mh_pristine_family "$3")" in
            ssh)      echo "Phase 2 restores the package default (sshd -T proven unchanged; no ALLOW_SSH_CHANGE), then sshd -t, reloads ssh and checks it listens" ;;
            journald) echo "Phase 2 restores the package default (effect proven unchanged), then restarts systemd-journald" ;;
            resolved) echo "Phase 2 restores the package default (effect proven unchanged), then try-reload-or-restart ${RESOLVED_UNIT} + getent ahosts ${RESOLVED_PROBE_HOST}" ;;
            *)        echo "Phase 2 restores the package default (effect proven unchanged; nothing to apply)" ;;
          esac ;;
        ssh)
          if [[ "$2" == "drift" && "${MH_SSH_STEP[$3]:-}" == "comments" ]]; then
            echo "Phase 2 installs it (only comment lines differ — no sshd setting changes; no ALLOW_SSH_CHANGE), then sshd -t, reloads ssh and checks it listens"
          elif [[ "$2" == "drift" && -n "${MH_SSH_STEP[$3]:-}" ]]; then
            echo "Phase 2 renders the SSH port step (${SSH_PLAN_CURRENT} -> ${SSH_PLAN_LISTEN}; no ALLOW_SSH_CHANGE), then sshd -t, restarts the socket and requires exactly ${SSH_PLAN_LISTEN}"
          elif [[ "$2" == "drift" && "$ALLOW_SSH_CHANGE" != "1" ]]; then
            echo "DIFFERS (diff above) — refused without ALLOW_SSH_CHANGE=1"
          else
            echo "Phase 2 ${verb}, then reloads ssh and checks it listens"
          fi ;;
        sysctl)   echo "Phase 2 ${verb}, then sysctl -e -p" ;;
        unit)     echo "Phase 2 ${verb}, then daemon-reload$([[ "$3" == *.timer ]] && printf ' + enable --now')$([[ "$2" == absent && "$3" == *.service && "$(mh_opt "$(mh_entry_opts "$3")" enable)" == new ]] && printf ' + enable --now (enable=new; a failed start is disabled again with a WARNING)')$([[ "$2" == drift && -n "$(mh_restart_units unit "$3" "$(mh_entry_opts "$3")")" ]] && printf ' + restart %s if it was active' "$(mh_restart_units unit "$3" "$(mh_entry_opts "$3")" | paste -sd, -)")" ;;
        journald) echo "Phase 2 ${verb}, then restarts systemd-journald" ;;
        networkd) echo "Phase 2 ${verb} (effective at the next systemd-networkd restart)" ;;
        plain)    echo "Phase 2 ${verb} (nothing is reloaded)" ;;
        danted)   echo "Phase 2 puts the repo's rules in (diff above; the rest of the file stays), then restarts $(mh_restart_units danted "$3" "$(mh_entry_opts "$3")" | paste -sd, -) if it was active" ;;
        resolved) echo "Phase 2 ${verb}, then try-reload-or-restart ${RESOLVED_UNIT} + getent ahosts ${RESOLVED_PROBE_HOST}" ;;
        *)        echo "Phase 2 ${verb}" ;;
      esac ;;
    *)                  echo "$2" ;;
  esac
}

# Phase 1, both roles. Read-only. Scans every entry of this role against <root>,
# shows the diff of every drift, validates every candidate Phase 2 would install,
# and stops HERE — before any mutation — on:
#   * a candidate its validator refuses;
#   * a retired file that cron, a unit or .env still names (FAIL, not WARN);
#   * a gated drop-in for a unit .env does not run;
#   * a legacy name with different content (unless ALLOW_UNIT_DRIFT=1: left as is);
#   * an ssh file that differs from the repo, unless ALLOW_SSH_CHANGE=1;
#   * a pristine file whose package default would change sshd -T (the effect of the
#     other families is proven by the host check, host_invariants_phase1).
# A pristine entry without a verified package default is a WARN ("cannot restore"), and
# so is a danted.conf the repo's rules cannot go into ("cannot apply"): never a stop. PHASE1_ONLY=1 reports the legacy and ssh drift instead of stopping,
# like the other drift gates. Fills MH_ROWS for the report.
managed_host_phase1() {
  local root="${1%/}" row dst src class state mode owner detail cand msg rc line refs t blocked=0
  local -a fail=() ssh_drift=() legacy_bad=() retired=() todo=()
  mh_candidate_dir_init
  mh_pristine_prepare
  MH_ROWS=()
  readarray -t MH_ROWS < <(scan_managed_host_files "$root")
  (( ${#MH_ROWS[@]} > 0 )) || { log "host files: no MANAGED_HOST_FILES entry for role ${NODE_ROLE:-main}"; return 0; }
  MH_RETIRED_PRESENT=()
  for row in "${MH_ROWS[@]}"; do
    IFS='|' read -r dst _ class state _ <<< "$row"
    if [[ "$class" == "absent" ]]; then retired+=("$dst"); fi
    if [[ "$class" == "absent" && "$state" == "present" ]]; then MH_RETIRED_PRESENT+=("$dst"); fi
  done

  log "host files (MANAGED_HOST_FILES, role ${NODE_ROLE:-main}):"
  for row in "${MH_ROWS[@]}"; do
    IFS='|' read -r dst src class state mode owner detail <<< "$row"
    if [[ "$state" == "cannot-restore" || "$state" == "cannot-apply" ]]; then
      warn "  $(printf '%-9s %-12s %s' "$class" "$state" "$dst") — ${detail} — left as it is"
    elif [[ "$state" == "cannot-render" || "$state" == "mask-conflict" ]]; then
      warn "  $(printf '%-9s %-12s %s' "$class" "$state" "$dst") — ${detail}"
    else
      log "  $(printf '%-9s %-12s %s' "$class" "$state" "$dst")${detail:+ — ${detail}}"
    fi
    case "$state" in
      present)
        refs="$(absent_ref_hits "$dst" "${retired[@]}")"
        if [[ -n "$refs" ]]; then
          printf '%s\n' "$refs" | sed 's/^/      /' >&2
          fail+=("${dst}: retired, but still named by the line(s) above — remove the reference first, or drop the absent entry")
        fi ;;
      gate-unit-mismatch|cannot-render) fail+=("${dst}: ${detail}") ;;
      mask-conflict)
        deploy_stop host_mask "$dst" "$detail"
        blocked=$(( blocked + 1 )) ;;
      legacy-drift)
        legacy_bad+=("${dst}|${src}")
        t="$(mh_opt "$(mh_entry_opts "$dst")" legacy)"
        mh_show_diff "$t" "$src" ;;
      absent|drift|rename)
        if [[ "$state" == "drift" && "$class" == "pristine" ]]; then mh_show_diff "$dst" "$src" "package default"
        elif [[ "$state" == "drift" && "$(mh_opt "$(mh_entry_opts "$dst")" render)" == "service-env" ]]; then
          mh_show_env_keys "$dst" "$src"
        elif [[ "$state" == "drift" ]]; then mh_show_diff "$dst" "$src"; fi
        log "  would install/update: ${dst} ($(mh_short_diff "$state" "$dst" "$src"))"
        # A migration step of a render=ssh-port file is not a hand edit: no knob.
        if [[ "$class" == "ssh" && "$state" == "drift" && -z "${MH_SSH_STEP[$dst]:-}" ]]; then ssh_drift+=("${dst}|${src}"); fi
        if cand="$(mh_candidate "$src" "$dst" "$mode")"; then
          todo+=("${class}|${cand}|${dst}")
        else
          fail+=("${dst}: cannot build a candidate from ${src}")
        fi ;;
    esac
  done

  # Validate after every candidate exists, so a timer finds its service.
  for t in "${todo[@]}"; do
    IFS='|' read -r class cand dst <<< "$t"
    msg="$(mh_validate "$class" "$cand" "$dst" 2>&1)" && rc=0 || rc=$?
    while IFS= read -r line; do
      [[ -n "$line" ]] || continue
      if [[ "$line" == WARN:* ]]; then warn "    ${dst}: ${line#WARN: }"; else log "    ${dst}: ${line}"; fi
    done <<< "$msg"
    (( rc == 0 )) || fail+=("${dst} (${class}): the validator refused the repo candidate — see above")
  done

  if (( ${#fail[@]} + blocked > 0 )); then
    for t in "${fail[@]}"; do
      warn "  ${t}"
      deploy_stop host_file "${t%%[: ]*}" "$t"
    done
    phase1_stop_end "host files" "host files: Phase 1 refused $(( ${#fail[@]} + blocked )) entr(y/ies) (above) — nothing was changed"
  fi

  if (( ${#legacy_bad[@]} > 0 )); then
    warn "host files with a legacy name whose content differs from the repo (diff above): ${legacy_bad[*]%%|*}"
    warn "  deploy.sh will not merge two different drop-ins: decide which is right, make the repo"
    warn "  copy say so, and remove the legacy file by hand."
    rc=0
    for t in "${legacy_bad[@]}"; do
      dst="${t%%|*}"; src="${t#*|}"; t="$(mh_opt "$(mh_entry_opts "$dst")" legacy)"
      drift_sides host_file_legacy "$t" "$t" "$src"
      drift_allowed host_file_legacy "$DRIFT_HASH" "$ALLOW_UNIT_DRIFT" && continue
      rc=1
      deploy_stop host_file_legacy "$t" "the old name of ${dst} holds other settings than the repo's file" "$DRIFT_HASH" "$DRIFT_HOST" "$DRIFT_REPO"
      deploy_stop_diff host_file_legacy "$DRIFT_HASH" "$t" "$DRIFT_DIFF"
    done
    if (( rc == 0 )); then
      warn "ALLOW_UNIT_DRIFT=1: continuing — those entries are left exactly as they are"
    else
      phase1_stop_end "host file legacy drift" "host file legacy drift (set ALLOW_UNIT_DRIFT=1 to deploy anyway and leave it as it is)"
    fi
  fi

  if (( ${#ssh_drift[@]} > 0 )); then
    if [[ "$ALLOW_SSH_CHANGE" == "1" ]]; then
      warn "ALLOW_SSH_CHANGE=1: Phase 2 WILL change the ssh configuration: ${ssh_drift[*]%%|*}"
      warn "  keep a SECOND ssh session open until the deploy reports OK (lockout risk)"
    else
      warn "ssh configuration differs from the repo (diff above): ${ssh_drift[*]%%|*}"
      warn "  deploy.sh never changes sshd / ssh.socket configuration on its own — a bad one locks you out."
      warn "  host is right: copy the host file byte-for-byte into deploy/host/ssh/ and redeploy"
      warn "  repo is right: open a SECOND ssh session, then: sudo ALLOW_SSH_CHANGE=1 bash scripts/redeploy.sh"
      for t in "${ssh_drift[@]}"; do
        dst="${t%%|*}"; src="${t#*|}"
        drift_sides ssh_config "$dst" "$dst" "$src"
        deploy_stop ssh_config "$dst" "the SSH settings of ${dst} are not the repo's" "$DRIFT_HASH" "$DRIFT_HOST" "$DRIFT_REPO"
        deploy_stop_diff ssh_config "$DRIFT_HASH" "$dst" "$DRIFT_DIFF"
      done
      phase1_stop_end "ssh configuration drift" "ssh configuration drift — refusing to deploy without ALLOW_SSH_CHANGE=1; nothing was changed"
    fi
  fi
}

# The opts field of the entry for <dst> (this role), for the report helpers.
# Is <src> (a repo path, e.g. deploy/warp-routes.service) the source of a
# MANAGED_HOST_FILES entry of this role? Such a file is installed and kept in sync by
# Phase 2 (where its gate is open), so the report-only unit drift gate skips it.
mh_registry_src() {
  local entry
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    if [[ "$MH_SRC" == "$1" && "$MH_ROLE" == "${NODE_ROLE:-main}" ]]; then return 0; fi
  done
  return 1
}

mh_entry_opts() {
  local entry
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    if [[ "$MH_DST" == "$1" && "$MH_ROLE" == "${NODE_ROLE:-main}" ]]; then printf '%s' "$MH_OPTS"; return 0; fi
  done
  return 0
}

# --- files nothing accounts for (Phase 1 report, never fatal) ----------------------
# Is there any unit file for <unit>? Read from disk as well as from systemd, so a
# template ("foo@.service") counts.
unit_file_known() {
  local d
  unit_exists "$1" && return 0
  for d in "$SYSTEMD_UNIT_DIR" /run/systemd/system /usr/local/lib/systemd/system /usr/lib/systemd/system /lib/systemd/system; do
    if [[ -e "${d}/${1}" ]]; then return 0; fi
  done
  return 1
}

# Files in UNMANAGED_SCAN_DIRS that are NOT (a) installed by the deploy for this
# role — MANAGED_HOST_FILES (gate open, legacy names too), retired entries,
# OUT_OF_REPO_HELPERS, the role's deploy/*.service|*.timer (relay: deploy/relay/ and
# the sysctl file vpn-relay-apply writes) — (b) owned by a package (one batched
# dpkg -S), or (c) matched by deploy/host/known-unmanaged.list under <root>.
# Prints "<path>|<mtime>|<kind>"; kind: unaccounted | orphan:<unit> (a drop-in whose
# unit does not exist — a gated-off entry's leftover shows up exactly like this).
scan_unaccounted_host_files() {
  local root="${1%/}" entry dst role f base line glob d mtime kind u legacy ok
  local -A known=() owned=()
  local -a globs=() found=() cand=() dirs=()
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" ]] || continue
    if [[ "$MH_CLASS" != "absent" ]] && ! mh_gate_open "$MH_OPTS"; then continue; fi
    known["$MH_DST"]=1
    legacy="$(mh_opt "$MH_OPTS" legacy)"
    if [[ -n "$legacy" ]]; then known["$legacy"]=1; fi
  done
  for entry in "${OUT_OF_REPO_HELPERS[@]}"; do
    IFS='|' read -r _ dst _ role _ <<< "$entry"
    if [[ "${role:-main}" == "${NODE_ROLE:-main}" ]]; then known["$dst"]=1; fi
  done
  shopt -s nullglob
  if [[ "${NODE_ROLE:-main}" == "relay" ]]; then
    while IFS= read -r base; do
      known["${SYSTEMD_UNIT_DIR}/${base}"]=1
    done < <(relay_unit_names "$root")
    known["$RELAY_SYSCTL_FILE"]=1
  else
    for f in "$root"/deploy/*.service "$root"/deploy/*.timer; do
      base="$(basename "$f")"
      [[ "$base" == *.example.* ]] && continue
      [[ "$base" == "${HY2_AUTH_UNIT_SRC##*/}" ]] && base="${HY2_AUTH_SERVICE_NAME_V:-$HY2_AUTH_DEFAULT_NAME}.service"
      known["${SYSTEMD_UNIT_DIR}/${base}"]=1
    done
  fi
  shopt -u nullglob
  if [[ -f "${root}/${KNOWN_UNMANAGED_LIST}" ]]; then
    while IFS= read -r line; do
      line="${line%%#*}"
      line="$(printf '%s' "$line" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
      if [[ -n "$line" ]]; then globs+=("$line"); fi
    done < "${root}/${KNOWN_UNMANAGED_LIST}"
  fi

  for d in "${UNMANAGED_SCAN_DIRS[@]}"; do
    readarray -t dirs < <(compgen -G "$d" || true)
    for f in "${dirs[@]}"; do
      [[ -d "$f" ]] || continue
      while IFS= read -r -d '' line; do found+=("$line"); done < <(
        find "$f" -maxdepth 2 \( -type d \( -name '*.wants' -o -name '*.requires' -o -name '*.upholds' \) -prune \) \
          -o -type f -print0 2>/dev/null)
    done
  done
  for f in "${found[@]}"; do
    [[ -n "${known[$f]:-}" ]] && continue
    ok=0
    for glob in "${globs[@]}"; do
      # shellcheck disable=SC2053  # the right-hand side IS the pattern
      if [[ "$f" == $glob ]]; then ok=1; break; fi
    done
    (( ok )) || cand+=("$f")
  done
  (( ${#cand[@]} > 0 )) || return 0
  if command -v dpkg >/dev/null 2>&1; then
    while IFS= read -r line; do
      [[ "$line" == diversion* || "$line" != *": /"* ]] && continue
      owned["${line#*: }"]=1
    done < <(dpkg -S "${cand[@]}" 2>/dev/null || true)
  fi
  for f in "${cand[@]}"; do
    [[ -n "${owned[$f]:-}" ]] && continue
    mtime="$(date -r "$f" '+%Y-%m-%d %H:%M' 2>/dev/null || echo '?')"
    kind="unaccounted"
    if [[ "$f" == "${SYSTEMD_UNIT_DIR}"/*.d/* ]]; then
      u="$(dropin_unit "$f")"
      if [[ -n "$u" ]] && ! unit_file_known "$u"; then kind="orphan:${u}"; fi
    fi
    printf '%s|%s|%s\n' "$f" "$mtime" "$kind"
  done | sort
}

# A dpkg conffile's state, for the report. deploy.sh never writes a conffile, except
# through a class pristine entry (back to the package default) — mh_conffile_note — and
# its own region of /etc/danted.conf (class danted).
conffile_state() {
  local path="$1" pkg want have
  [[ -e "$path" ]] || { echo "absent"; return 0; }
  command -v dpkg-query >/dev/null 2>&1 || { echo "unknown (no dpkg-query)"; return 0; }
  pkg="$(dpkg -S "$path" 2>/dev/null | awk -F': ' 'NR == 1 { print $1 }' || true)"
  pkg="${pkg%%,*}"
  [[ -n "$pkg" ]] || { echo "not owned by a package"; return 0; }
  # shellcheck disable=SC2016  # a dpkg-query format string, not a shell expansion
  want="$(dpkg-query -W -f='${Conffiles}\n' "$pkg" 2>/dev/null | awk -v p="$path" '$1 == p { print $2 }' || true)"
  [[ -n "$want" ]] || { echo "owned by ${pkg}, not a conffile"; return 0; }
  have="$(md5sum "$path" | awk '{ print $1 }')"
  if [[ "$have" == "$want" ]]; then
    echo "stock ${pkg} conffile (unmodified)"
  else
    echo "MODIFIED ${pkg} conffile — local edits"
  fi
}

# What the deploy does with a MODIFIED conffile <path>: its pristine entry's state, or
# nothing at all without one.
mh_conffile_note() {
  local row dst class state detail
  for row in "${MH_ROWS[@]}"; do
    IFS='|' read -r dst _ class state _ _ detail <<< "$row"
    [[ "$dst" == "$1" && "$class" == "pristine" ]] || continue
    case "$state" in
      absent|drift)   echo "; Phase 2 restores the package default (class pristine)" ;;
      cannot-restore) echo "; class pristine ${detail}" ;;
      *)              echo "; class pristine: ${state}" ;;
    esac
    return 0
  done
  echo "; deploy.sh leaves it alone — no pristine entry (docs/host-state.md)"
}

# Phase 1, both roles: the registry gates, then the two informational scans.
host_state_phase1() {
  local row p mtime kind t
  managed_host_phase1 "$1"
  MH_UNACCOUNTED=()
  readarray -t MH_UNACCOUNTED < <(scan_unaccounted_host_files "$1")
  if (( ${#MH_UNACCOUNTED[@]} > 0 )); then
    warn "host files nothing accounts for (${#MH_UNACCOUNTED[@]}) — not deployed, not a package file, not in ${KNOWN_UNMANAGED_LIST} (informational):"
    for row in "${MH_UNACCOUNTED[@]}"; do
      IFS='|' read -r p mtime kind <<< "$row"
      warn "    ${p}  (mtime ${mtime})$( [[ "$kind" == orphan:* ]] && printf ' — orphan drop-in for absent unit %s' "${kind#orphan:}")"
    done
  else
    log "host files nothing accounts for: none"
  fi
  MH_CONFFILES=()
  if [[ "${NODE_ROLE:-main}" == "main" ]]; then
    for p in "${CONFFILE_REPORT_PATHS[@]}"; do
      t="$(conffile_state "$p")"
      if [[ "$t" == MODIFIED* ]]; then t+="$(mh_conffile_note "$p")"; fi
      MH_CONFFILES+=("${p}|${t}")
      log "conffile ${p}: ${MH_CONFFILES[-1]#*|}"
    done
  fi
}

# Phase 1 report section, both roles.
host_state_report_block() {
  local row dst src class state mode owner detail p mtime kind
  printf '\n  --- Host files (MANAGED_HOST_FILES, role %s — docs/host-state.md) ---\n' "${NODE_ROLE:-main}"
  if (( ${#MH_ROWS[@]} == 0 )); then
    printf '    none for this role\n'
  else
    for row in "${MH_ROWS[@]}"; do
      IFS='|' read -r dst src class state mode owner detail <<< "$row"
      printf '    %-9s %-12s %s\n' "$class" "$state" "$dst"
      printf '        -> %s\n' "$(mh_action_text "$class" "$state" "$dst")"
      if [[ -n "$detail" ]]; then printf '           %s\n' "$detail"; fi
    done
  fi
  for row in "${MH_CONFFILES[@]}"; do
    printf '    conffile %s : %s\n' "${row%%|*}" "${row#*|}"
  done
  printf '\n  --- Host files nothing accounts for (WARN, not fatal) ---\n'
  if (( ${#MH_UNACCOUNTED[@]} == 0 )); then
    printf '    none\n'
  else
    for row in "${MH_UNACCOUNTED[@]}"; do
      IFS='|' read -r p mtime kind <<< "$row"
      if [[ "$kind" == orphan:* ]]; then
        printf '    WARN %-60s %s  orphan drop-in for absent unit %s\n' "$p" "$mtime" "${kind#orphan:}"
      else
        printf '    WARN %-60s %s\n' "$p" "$mtime"
      fi
    done
    printf '    install it from the repo (MANAGED_HOST_FILES), retire it (class absent),\n'
    printf '    or record why it stays in %s\n' "$KNOWN_UNMANAGED_LIST"
  fi
}

# --------------------------------------------------------------------------- #
# The SSH port (SSH PORT block at the top; docs/host-state.md#the-ssh-port)
# --------------------------------------------------------------------------- #
# Where the helper keeps the migration state — staged by Phase 2 with the host files
# (empty without a plan: nothing of the SSH port is touched then).
ssh_port_state_path() {
  if [[ -n "$SSH_PLAN_ACTION" && "$SSH_PLAN_ACTION" != "refused" ]]; then
    printf '%s/var/lib/vpn-bot/ssh-migration.json' "$SSH_PORT_ROOT"
  fi
}

# Phase 1, both roles, read-only, BEFORE the host-file scan: the two render=ssh-port
# entries are rendered from this answer. A refusal stops here — nothing changed —
# unless PHASE1_ONLY=1 (reported; the two entries then read cannot-render).
ssh_port_phase1() {
  local root="${1%/}" out err rc line k v entry tpl planned
  mh_candidate_dir_init
  if [[ ! -f "${root}/${SSH_PORT_HELPER_REL}" ]]; then
    # No plan: a render=ssh-port entry then reads cannot-render, which stops Phase 1.
    warn "ssh port: the checkout has no ${SSH_PORT_HELPER_REL} — no SSH port plan"
    SSH_PLAN_STATUS="ssh port: not checked (no ${SSH_PORT_HELPER_REL} in the checkout)"
    return 0
  fi
  SSH_PORT_HELPER="${MH_CAND_DIR}/vpn-bot-ssh-port"
  cp "${root}/${SSH_PORT_HELPER_REL}" "$SSH_PORT_HELPER" \
    || STOP="tmp_files ${MH_CAND_DIR}" die "cannot copy ${root}/${SSH_PORT_HELPER_REL} into ${MH_CAND_DIR}; nothing was changed"
  err="$(mktemp)" || STOP="tmp_files ${TMPDIR:-/tmp}" die "cannot create a temporary file; nothing was changed"
  out="$(ssh_port_helper "$root" plan 2>"$err")" && rc=0 || rc=$?
  while IFS= read -r line; do
    if [[ -n "$line" ]]; then warn "  ssh port helper: ${line}"; fi
  done < "$err"
  rm -f "$err"
  # key=value lines, read as data — never evaluated.
  while IFS= read -r line; do
    k="${line%%=*}"; v="${line#*=}"
    case "$k" in
      ssh_port)     SSH_PLAN_PORT="$v" ;;
      action)       SSH_PLAN_ACTION="$v" ;;
      current)      SSH_PLAN_CURRENT="$v" ;;
      listen)       SSH_PLAN_LISTEN="$v" ;;
      from)         SSH_PLAN_FROM="$v" ;;
      to)           SSH_PLAN_TO="$v" ;;
      proof)        SSH_PLAN_PROOF="$v" ;;
      proof_detail) SSH_PLAN_PROOF_DETAIL="$v" ;;
      status)       SSH_PLAN_STATUS="$v" ;;
      error)        SSH_PLAN_ERROR="$v" ;;
    esac
  done <<< "$out"
  if (( rc != 0 )); then
    SSH_PLAN_ACTION="refused"; SSH_PLAN_LISTEN=""
    SSH_PLAN_STATUS="ssh port: REFUSED — ${SSH_PLAN_ERROR:-the helper exited ${rc} (see above)}"
    phase1_stop ssh_port "$ENV_FILE" "${SSH_PLAN_STATUS} — nothing was changed"
    return 0
  fi
  log "${SSH_PLAN_STATUS}"
  # A drift of a render=ssh-port file that is exactly the rendering of the ports ssh
  # listens on now is a migration step, not a hand edit: no ALLOW_SSH_CHANGE.
  MH_SSH_STEP=()
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" && "$(mh_opt "$MH_OPTS" render)" == "ssh-port" ]] || continue
    [[ -f "$MH_DST" ]] || continue
    tpl="$MH_SRC"
    planned="$(mh_render_src "$root" "$tpl" "$SSH_PLAN_LISTEN")" || continue
    if ! cmp -s "$planned" "$MH_DST" && mh_ssh_port_step "$root" "$MH_DST"; then MH_SSH_STEP["$MH_DST"]=1; fi
  done
  return 0
}

# The setting lines of an sshd_config fragment: no full-line comment, no blank line,
# no trailing blank (sshd has no inline comments — "#" later in a line is a value).
mh_ssh_settings() { sed -e 's/[[:space:]]*$//' -e '/^[[:space:]]*#/d' -e '/^$/d' "$1"; }

# An ssh file whose host copy differs from the repo ONLY in comment and blank lines
# (a translated comment, Z07-018) changes no sshd setting: it is no hand edit, and
# reinstalling it needs no ALLOW_SSH_CHANGE. Marked as such in MH_SSH_STEP (value
# "comments"); Phase 2 still runs sshd -t, reloads ssh and checks it listens. Both
# roles, after ssh_port_phase1 (which resets MH_SSH_STEP).
mh_ssh_comment_steps() {
  local root="${1%/}" entry
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" && "$MH_CLASS" == "ssh" ]] || continue
    [[ -z "$(mh_opt "$MH_OPTS" render)" ]] || continue
    [[ -f "$MH_DST" && ! -L "$MH_DST" && -f "${root}/${MH_SRC}" ]] || continue
    cmp -s "${root}/${MH_SRC}" "$MH_DST" && continue
    if [[ "$(mh_ssh_settings "${root}/${MH_SRC}")" == "$(mh_ssh_settings "$MH_DST")" ]]; then
      MH_SSH_STEP["$MH_DST"]="comments"
      log "ssh: ${MH_DST} differs from the repo only in comment lines — reinstalled without ALLOW_SSH_CHANGE"
    fi
  done
  return 0
}

# Phase 2, both roles, armed, after the helpers and before install_managed_host_files.
# Phase 1 of a migration on main: SSH_PLAN_TO is opened in the firewall FIRST — open
# before anything listens costs nothing, the other order would leave the socket behind
# a closed port. A failure is rollback_now, which removes the rule again.
# Only a rule THIS call added is undone by a rollback (the helper's last line says
# added=yes|no): a 'vpn-bot:ssh-migration' rule already there stays. A failed call may
# have added one before its check failed — nothing was there then, so it is undone.
ssh_port_phase2_pre() {
  local out
  [[ "$SSH_PLAN_ACTION" == "start" ]] || return 0
  SSH_FW_OPENED=1
  out="$(ssh_port_helper "$APP_DIR" firewall-open --port "$SSH_PLAN_TO" 2>&1)" \
    || rollback_now "ssh port: could not open ${SSH_PLAN_TO} in the firewall before phase 1: ${out}"
  if [[ "${out##*$'\n'}" != "added=yes" ]]; then SSH_FW_OPENED=0; fi
  log "  ssh port: ${out%$'\n'added=*}"
}

# Phase 2, both roles, armed, right after install_managed_host_files (its post-check —
# sshd -t, the socket active, exactly the planned ports — has passed): the state file.
# Before the host invariants: they judge the migration from it.
ssh_port_phase2_post() {
  local out
  case "$SSH_PLAN_ACTION" in
    start)
      out="$(ssh_port_helper "$APP_DIR" record --action start --from "$SSH_PLAN_FROM" --to "$SSH_PLAN_TO" 2>&1)" \
        || rollback_now "ssh port: cannot write the migration state: ${out}"
      log "  ssh port: phase 1 — ${SSH_SOCKET_UNIT} listens on ${SSH_PLAN_LISTEN}; ${out}" ;;
    finish|cancel)
      out="$(ssh_port_helper "$APP_DIR" record --action "$SSH_PLAN_ACTION" --from "$SSH_PLAN_FROM" --to "$SSH_PLAN_TO" \
               --proof-kind "$SSH_PLAN_PROOF" --proof-detail "$SSH_PLAN_PROOF_DETAIL" 2>&1)" \
        || rollback_now "ssh port: cannot write the migration state: ${out}"
      log "  ssh port: ${SSH_PLAN_ACTION} — ${SSH_SOCKET_UNIT} listens on ${SSH_PLAN_LISTEN}; ${out}" ;;
  esac
  return 0
}

# The rollback's part (host_files_rollback): the UFW rule phase 1 opened goes again.
ssh_port_rollback() {
  local out rc
  (( SSH_FW_OPENED )) && [[ -n "$SSH_PLAN_TO" && -n "$SSH_PORT_HELPER" ]] || return 0
  out="$(ssh_port_helper "$APP_DIR" firewall-undo --port "$SSH_PLAN_TO" 2>&1)"; rc=$?
  echo "ssh port firewall (opened by this deploy): ${out//$'\n'/; }: rc=${rc}"
}

# After DEPLOY OK, both roles, disarmed: never a rollback, never a failed deploy.
#   finish  the old port(s) leave the firewall now — not inside the armed part, so a
#           rollback finds the firewall exactly as it was (leaving a port open is the
#           safe direction; a rule the helper cannot remove is a note).
#   cancel  the rule phase 1 opened for the dropped target goes.
#   start / wait  vpn-bot-ssh-port.service once: the proof may be here already (a
#           relay's filter was just confirmed by main's probe). The unit takes the
#           deploy lock, so ours is released first.
# Sets SSH_FINAL_STATUS, the line DEPLOY OK prints.
ssh_port_after_deploy() {
  local out rc line
  if [[ -z "$SSH_PLAN_ACTION" || -z "$SSH_PORT_HELPER" ]]; then
    SSH_FINAL_STATUS="${SSH_PLAN_STATUS:-ssh port: not checked}"; return 0
  fi
  case "$SSH_PLAN_ACTION" in
    finish)
      while IFS= read -r line; do
        if [[ -n "$line" ]]; then log "ssh port: ${line}"; fi
      done < <(ssh_port_helper "$APP_DIR" firewall-close --from "$SSH_PLAN_FROM" --to "$SSH_PLAN_TO" 2>&1 || true) ;;
    cancel)
      out="$(ssh_port_helper "$APP_DIR" firewall-undo --port "$SSH_PLAN_FROM" 2>&1)" || true
      log "ssh port: ${out}" ;;
    start|wait)
      if [[ -n "$LOCK_FD" ]]; then exec {LOCK_FD}>&-; LOCK_FD=""; fi
      log "ssh port: looking for the proof now (systemctl start ${SSH_PORT_UNIT})"
      out="$(systemctl start "$SSH_PORT_UNIT" 2>&1)" && rc=0 || rc=$?
      if (( rc != 0 )); then
        warn "ssh port: ${SSH_PORT_UNIT} failed (rc ${rc}${out:+: ${out}}) — the old port stays open; the unit's journal says why"
      fi ;;
  esac
  SSH_FINAL_STATUS="$(ssh_port_helper "$APP_DIR" status 2>/dev/null)" || SSH_FINAL_STATUS="$SSH_PLAN_STATUS"
  return 0
}

# The Phase 1 report section, both roles.
ssh_port_report_block() {
  printf '\n  --- SSH port (SSH_PORT in .env — docs/host-state.md#the-ssh-port) ---\n'
  printf '    %s\n' "${SSH_PLAN_STATUS:-not checked}"
  if [[ -n "$SSH_PLAN_CURRENT" ]]; then
    printf '    SSH_PORT=%s; %s listens on %s now; Phase 2 renders the ssh files for %s\n' \
      "${SSH_PLAN_PORT:-?}" "$SSH_SOCKET_UNIT" "$SSH_PLAN_CURRENT" "${SSH_PLAN_LISTEN:-<nothing>}"
  fi
  case "$SSH_PLAN_ACTION" in
    keyless) printf '    no personal key in root'"'"'s authorized_keys: the port does not move (RELAY PERSONAL KEY)\n' ;;
    start)   printf '    phase 1: both ports listen, the old one is not touched; the new one is closed only after a proof\n' ;;
    finish)  printf '    proof: %s — %s\n' "$SSH_PLAN_PROOF" "$SSH_PLAN_PROOF_DETAIL" ;;
    refused) printf '    a real deploy stops here; nothing is changed\n' ;;
  esac
}

# --------------------------------------------------------------------------- #
# UFW (the UFW block at the top; docs/host-state.md#the-firewall-ufw) — main only
# --------------------------------------------------------------------------- #
# The helper of the commit being deployed (Phase 1 copies it into MH_CAND_DIR, so Phase
# 2 and the rollback speak the same version), through python3 -I. Under DEPLOY_SELFTEST
# it refuses to run without UFW_ROOT: a test never reaches the real firewall.
ufw_helper() {
  local repo="${1%/}" bin
  shift
  if [[ "${DEPLOY_SELFTEST:-0}" == "1" && -z "$UFW_ROOT" ]]; then
    echo "DEPLOY_SELFTEST: UFW_ROOT is empty — refusing to run vpn-bot-ufw-apply against the real firewall"
    return 5
  fi
  bin="${UFW_HELPER:-${repo}/${UFW_HELPER_REL}}"
  local -a args=(--env "$ENV_FILE" --repo "$repo")
  if [[ -n "$SSH_PORT_HELPER" ]]; then args+=(--ssh-port-helper "$SSH_PORT_HELPER"); fi
  if [[ -n "$UFW_ROOT" ]]; then args+=(--root "$UFW_ROOT"); fi
  python3 -I "$bin" "${args[@]}" "$@"
}

# The value of <key> in the helper's key=value lines <text> (the last one wins).
ufw_kv() {
  local line v=""
  while IFS= read -r line; do
    if [[ "$line" == "$1="* ]]; then v="${line#*=}"; fi
  done <<< "$2"
  printf '%s' "$v"
}

# The plan (key=value lines, read as data — never evaluated) as lines for a human.
ufw_plan_text() {
  local line k v a b c d e
  while IFS= read -r line; do
    k="${line%%=*}"; v="${line#*=}"
    case "$k" in
      error)     printf 'ERROR: %s\n' "$v" ;;
      active)    printf 'ufw active: %s%s\n' "$v" "$([[ "$v" == no ]] && printf ' — Phase 2 enables it under a dead-man')" ;;
      policy)    IFS='|' read -r a b c <<< "$v"
                 if [[ "$c" == "-" ]]; then printf 'policy %-9s %s (not managed)\n' "$a" "$b"
                 elif [[ "$b" == "$c" ]]; then printf 'policy %-9s %s\n' "$a" "$b"
                 else printf 'policy %-9s %s -> %s (Phase 2%s)\n' "$a" "$b" "$c" "$([[ "$a" == incoming ]] && printf ', under a dead-man')"; fi ;;
      ssh_ports) printf 'ssh ports in the set: %s' "$v" ;;
      ssh_source) printf ' (%s)\n' "$v" ;;
      ssh_live)  printf 'sshd listens on: %s' "${v:-<none found — nothing is deleted>}" ;;
      ssh_live_why) printf ' (%s)\n' "$v" ;;
      module)    IFS='|' read -r a b c <<< "$v"; printf 'module %-13s %-3s %s\n' "$a" "$b" "$([[ "$b" == off ]] && printf '(%s)' "$c")" ;;
      rule)      IFS='|' read -r a b c d e <<< "$v"
                 printf '%-6s %-12s %s — %s\n' "$a" "$b" "'${d}'" "$e" ;;
      note)      printf 'note: %s\n' "$v" ;;
      listener)  IFS='|' read -r a b c d e <<< "$v"
                 [[ "$a" == ok ]] || printf 'listener %-6s %s/%s on %s — %s\n' "$a" "$c" "$b" "$d" "$e" ;;
      listeners) printf 'listeners: %s\n' "$v" ;;
      deadman)   [[ "$v" == none ]] || printf 'dead-man: %s\n' "$v" ;;
      summary)   printf 'summary: %s\n' "$v" ;;
    esac
  done <<< "$1"
}

# Phase 1, main, read-only, after the SSH port plan (its `listen` set is the ssh part of
# the UFW set). A refused plan, a host without ufw and a public listener that is neither
# allowed nor declared closed stop here — before any mutation (PHASE1_ONLY=1: reported).
ufw_phase1() {
  local root="${1%/}" line code=ufw_plan stops="$DEPLOY_STOPS"
  local -a fail=()
  [[ "${NODE_ROLE:-main}" == "main" ]] || return 0
  if [[ ! -f "${root}/${UFW_HELPER_REL}" ]]; then
    warn "ufw: the checkout has no ${UFW_HELPER_REL} — the firewall is not managed by this deploy"
    return 0
  fi
  mh_candidate_dir_init
  UFW_HELPER="${MH_CAND_DIR}/vpn-bot-ufw-apply"
  cp "${root}/${UFW_HELPER_REL}" "$UFW_HELPER" \
    || STOP="tmp_files ${MH_CAND_DIR}" die "cannot copy ${root}/${UFW_HELPER_REL} into ${MH_CAND_DIR}; nothing was changed"
  UFW_PLAN_OUT="$(ufw_helper "$root" plan --ssh-ports "$SSH_PLAN_LISTEN" 2>&1)" && UFW_PLAN_RC=0 || UFW_PLAN_RC=$?
  log "UFW (scripts/vpn-bot-ufw-apply plan; docs/host-state.md#the-firewall-ufw):"
  while IFS= read -r line; do log "  ${line}"; done < <(ufw_plan_text "$UFW_PLAN_OUT")
  if [[ "$(ufw_kv result "$UFW_PLAN_OUT")" != "ok" ]]; then
    fail+=("the UFW plan was refused: $(ufw_kv error "$UFW_PLAN_OUT") (exit ${UFW_PLAN_RC}${UFW_PLAN_OUT:+; last line: ${UFW_PLAN_OUT##*$'\n'}})")
  elif [[ "$(ufw_kv ufw "$UFW_PLAN_OUT")" != "present" || -n "$(ufw_kv error "$UFW_PLAN_OUT")" ]]; then
    fail+=("ufw: $(ufw_kv error "$UFW_PLAN_OUT") — the main server's firewall is managed by the repo")
  elif [[ "$(ufw_kv listeners "$UFW_PLAN_OUT")" == "fail" ]]; then
    code=ufw_listener
    fail+=("ufw: a public listener is neither allowed by the set nor declared closed (the 'listener FAIL' lines above): declare it in deploy/host/ufw/extra.list ('main|closed <port>/<proto>|<why>'), allow it there, or stop it")
  elif [[ "$(ufw_kv listeners "$UFW_PLAN_OUT")" == "unknown" ]]; then
    warn "ufw: \`ss\` failed — the listeners are not checked"
  fi
  if [[ "$(ufw_kv summary "$UFW_PLAN_OUT")" == *"enable=yes"* || "$(ufw_kv summary "$UFW_PLAN_OUT")" != *"policy_changes=0"* ]]; then
    warn "ufw: Phase 2 changes the incoming policy or enables ufw under a dead-man: it stays only with a proof — a NEW ssh"
    warn "  connection from outside, or «Подтвердить» in the bot — within 10 minutes, else it is reverted by itself"
  fi
  (( ${#fail[@]} > 0 )) || return 0
  for line in "${fail[@]}"; do warn "  ${line}"; done
  if [[ "$code" == ufw_listener ]]; then
    # One stop per listener: `listener=FAIL|<proto>|<port>|<address>|<process and why>`.
    while IFS= read -r line; do
      [[ "$line" == "listener=FAIL|"* ]] || continue
      deploy_stop ufw_listener "" "$(ufw_plan_text "$line")"
    done <<< "$UFW_PLAN_OUT"
  fi
  (( DEPLOY_STOPS > stops )) || deploy_stop "$code" "" "${fail[0]}"
  phase1_stop_end "ufw" "ufw: ${fail[0]} — nothing was changed"
}

# The Phase 1 report section.
ufw_report_block() {
  local line
  [[ "${NODE_ROLE:-main}" == "main" ]] || return 0
  printf '\n  --- UFW (scripts/vpn-bot-ufw-apply — docs/host-state.md#the-firewall-ufw) ---\n'
  if [[ -z "$UFW_HELPER" ]]; then printf '    not checked (no %s in the checkout)\n' "$UFW_HELPER_REL"; return 0; fi
  while IFS= read -r line; do printf '    %s\n' "$line"; done < <(ufw_plan_text "$UFW_PLAN_OUT")
}

# Phase 2, main, armed, right after the helpers are installed and before the SSH port
# opens anything: the UFW state the rollback puts back.
ufw_phase2_save() {
  local out
  [[ -n "$UFW_HELPER" ]] || return 0
  UFW_SNAPSHOT="${MH_CAND_DIR}/ufw-snapshot"
  out="$(ufw_helper "$APP_DIR" save --dir "$UFW_SNAPSHOT" 2>&1)" \
    || rollback_now "ufw: cannot save the UFW state before changing it: ${out}"
  UFW_SAVED=1
  log "  ${out##*$'\n'}"
}

# Phase 2, main, armed, after the host files and the SSH port state: apply the set as
# Phase 1 planned it, then the listener check. Either failing is rollback_now.
ufw_phase2_apply() {
  local out rc line
  [[ -n "$UFW_HELPER" ]] || return 0
  log "ufw: apply (ssh ports ${SSH_PLAN_LISTEN:-from the helper})"
  out="$(ufw_helper "$APP_DIR" apply --ssh-ports "$SSH_PLAN_LISTEN" 2>&1)" && rc=0 || rc=$?
  while IFS= read -r line; do if [[ -n "$line" ]]; then log "  ${line}"; fi; done <<< "$out"
  (( rc == 0 )) || rollback_now "ufw: vpn-bot-ufw-apply apply failed (exit ${rc}) — the lines above say why"
  out="$(ufw_helper "$APP_DIR" listeners --ssh-ports "$SSH_PLAN_LISTEN" 2>&1)" && rc=0 || rc=$?
  case "$rc" in
    0) log "  ufw: every public TCP listener and every module UDP port is allowed or declared closed" ;;
    4) while IFS= read -r line; do
         if [[ "$line" == "listener=FAIL|"* ]]; then warn "  ${line#listener=}"; fi
       done <<< "$out"
       rollback_now "ufw: a public listener is neither allowed nor declared closed (above)" ;;
    *) warn "ufw: the listener check could not run (exit ${rc}): ${out##*$'\n'}" ;;
  esac
}

# The rollback's part (host_files_rollback): the UFW state saved before this deploy.
ufw_rollback() {
  local out rc
  (( UFW_SAVED )) && [[ -n "$UFW_HELPER" && -n "$UFW_SNAPSHOT" ]] || return 0
  out="$(ufw_helper "$APP_DIR" restore --dir "$UFW_SNAPSHOT" 2>&1)"; rc=$?
  echo "ufw restored to the state saved before this deploy: ${out//$'\n'/; }: rc=${rc}"
}

# After DEPLOY OK (and after the SSH port's own step, which may close an old port):
# the line DEPLOY OK prints. Never a rollback.
ufw_after_deploy() {
  [[ -n "$UFW_HELPER" ]] || return 0
  UFW_FINAL_STATUS="$(ufw_helper "$APP_DIR" status 2>/dev/null)" || UFW_FINAL_STATUS="ufw: status could not be read"
}

# --------------------------------------------------------------------------- #
# Host-path backup — ONE mechanism for every file a deploy creates, changes or
# removes outside the checkout: MANAGED_HOST_FILES of both roles and the relay's
# helper/unit/sysctl file. Built on stage_path, so every copy lands in $STAGE and
# therefore in the archive and its verified manifest. restore_host_paths puts each
# path back from $STAGE, or removes it when it did not exist before the deploy.
# --------------------------------------------------------------------------- #
stage_host_paths() {
  local p
  for p in "$@"; do
    [[ -n "$p" && -z "${HOST_STAGED[$p]:-}" ]] || continue
    HOST_STAGED["$p"]=1
    HOST_STAGED_ORDER+=("$p")
    stage_path "$p"
  done
}

# One report line per path, in staging order. Rollback context: never stops early.
restore_host_paths() {
  local p
  if [[ -z "$STAGE" || ! -d "$STAGE" ]]; then
    echo "backup stage MISSING — host files NOT restored — MANUAL ACTION REQUIRED (archive: ${ARCHIVE:-<none>})"
    return 0
  fi
  for p in "${HOST_STAGED_ORDER[@]}"; do
    mh_selftest_fence "$p"
    if [[ -e "${STAGE}${p}" || -L "${STAGE}${p}" ]]; then
      cp -a "${STAGE}${p}" "$p"; echo "restore ${p}: rc=$?"
    else
      rm -f "$p"; echo "remove ${p} (absent before the deploy): rc=$?"
    fi
  done
}

# Install <src> as <dst> atomically: a hidden temporary next to <dst> (same file
# system; a name no reader picks up — not *.conf, *.service, ...) gets the mode and
# owner first, then one rename replaces <dst>. A reader (systemd, sshd, logrotate)
# sees the old file or the new one, never a half-written or wrong-mode one.
mh_install_atomic() {   # $1 src, $2 dst, $3 mode, $4 owner:group
  local tmp
  tmp="$(dirname "$2")/.$(basename "$2").vpnbot-new.$$"
  rm -f "$tmp"
  if ! install -o "${4%%:*}" -g "${4#*:}" -m "$3" "$1" "$tmp"; then rm -f "$tmp"; return 1; fi
  if ! mv -f "$tmp" "$2"; then rm -f "$tmp"; return 1; fi
}

# Did <path> exist when Phase 2 staged it?
mh_existed_before() { [[ -e "${STAGE}${1}" || -L "${STAGE}${1}" ]]; }

# Pre-deploy enable/active state of a unit Phase 2 is about to touch (once).
mh_note_unit() {
  [[ -n "${MH_UNIT_PRE_ENABLED[$1]+x}" ]] && return 0
  MH_UNIT_PRE_ENABLED["$1"]="$(systemctl is-enabled "$1" 2>/dev/null || true)"
  MH_UNIT_PRE_ACTIVE["$1"]="$(systemctl is-active "$1" 2>/dev/null || true)"
  MH_UNITS_TOUCHED+=("$1")
}

# Did this run mask <unit> (class masked)?
mh_masked_by_us() {
  local row class dst
  for row in "${MH_CHANGED[@]}"; do
    IFS='|' read -r class dst _ <<< "$row"
    if [[ "$class" == "masked" && "$(basename "$dst")" == "$1" ]]; then return 0; fi
  done
  return 1
}

mh_is_unit_file() { [[ "$1" == "${SYSTEMD_UNIT_DIR}/"* && "$1" =~ \.(service|timer|socket|path)$ ]]; }

# The units a change of the entry <dst> restarts, one per line — Phase 2 restarts those
# that were ACTIVE before the deploy (mh_restart_changed_units). A *.service file of
# class unit restarts itself; opts restart=<unit>[,<unit>] names more (the unit an
# environment file feeds, a drop-in whose change needs a restart), @gate among them the
# unit of the entry's protocol (mh_gate_unit). A timer, a drop-in without the opt and
# every other class restart nothing.
mh_restart_units() {   # $1 class, $2 dst, $3 opts
  local extra u
  local -a list=() more=()
  if [[ "$1" == "unit" && "$2" == "${SYSTEMD_UNIT_DIR}/"*.service && "$(dirname "$2")" == "$SYSTEMD_UNIT_DIR" \
        && "$2" != *@.service ]]; then
    list+=("$(basename "$2")")
  fi
  extra="$(mh_opt "$3" restart)"
  # restart=- : a change restarts nothing (the unit reads the file at its next start).
  if [[ "$extra" == "-" ]]; then return 0; fi
  if [[ -n "$extra" ]]; then IFS=',' read -r -a more <<< "$extra"; list+=("${more[@]}"); fi
  for u in "${list[@]}"; do
    if [[ "$u" == "@gate" ]]; then u="$(mh_gate_unit "$(mh_opt "$3" gate)")"; fi
    [[ -n "$u" ]] && printf '%s\n' "$u"
  done
  return 0
}

# Is <unit> one of the sidecars restart_sidecar_units restarts after vpn-bot anyway?
mh_is_sidecar() {
  local s
  local -a list=("${SIDECAR_UNITS[@]}")
  (( ${#list[@]} > 0 )) || readarray -t list < <(sidecar_units)
  for s in "${list[@]}"; do [[ "$s" == "$1" ]] && return 0; done
  return 1
}

# Phase 2, once the changed unit files are loaded (daemon-reload): restart every unit a
# changed entry names (mh_restart_units) that was active before the deploy — once, with
# the sidecars' wait (wait_unit_active: active within SIDECAR_ACTIVE_WAIT). A unit that
# was not active is left so: the deploy never starts what was not running. The sidecars
# are left to restart_sidecar_units, which restarts them after vpn-bot and the
# shared-WAL gate anyway. A unit that does not come back is rollback_now: the rollback
# puts its old file back and restarts it on that (host_files_rollback).
mh_restart_changed_units() {
  local row class dst how u post rc opts
  local -A seen=()
  for row in "${MH_CHANGED[@]}"; do
    IFS='|' read -r class dst how <<< "$row"
    case "$how" in absent|drift|rename) ;; *) continue ;; esac
    opts="$(mh_entry_opts "$dst")"
    # A first install with enable=new is started by mh_enable_new_services instead.
    if [[ "$how" == "absent" && "$(mh_opt "$opts" enable)" == "new" ]]; then continue; fi
    while IFS= read -r u; do
      [[ -n "$u" && -z "${seen[$u]:-}" ]] || continue
      seen[$u]=1
      if [[ "${MH_UNIT_PRE_ACTIVE[$u]:-}" != "active" ]]; then
        log "  ${u}: ${dst} changed; ${u} was ${MH_UNIT_PRE_ACTIVE[$u]:-not active} before the deploy — not started"
        continue
      fi
      if mh_is_sidecar "$u"; then
        log "  ${u}: ${dst} changed; restarted with the sidecars once vpn-bot is up (restart_sidecar_units)"
        continue
      fi
      log "  restarting ${u} (active before the deploy; ${dst} changed)"
      MH_RESTARTED+=("$u")
      systemctl restart "$u" && rc=0 || rc=$?
      if ! post="$(wait_unit_active "$u" "$SIDECAR_ACTIVE_WAIT")"; then
        rollback_now "${u} did not come back after ${dst} changed: active before, ${post} after ${SIDECAR_ACTIVE_WAIT}s (systemctl restart rc=${rc})"
        # shellcheck disable=SC2317  # reached when a test replaces rollback_now
        return 1
      fi
      log "  ${u}: restarted — active"
    done < <(mh_restart_units "$class" "$dst" "$opts")
  done
  return 0
}

# Phase 2, after restart_sidecar_units (a new sidecar opens vpn.db too, so only once
# vpn-bot is up and the shared-WAL ownership gate passed): opts enable=new — a *.service this run installed where
# none existed before is enabled and started (its gate says the feature is on). One
# that does not come up is disabled again with a WARNING and the deploy goes on: the
# feature never ran on this host, so nothing that worked is broken. The rollback
# disables what this enabled (MH_ENABLED_BY_US).
mh_enable_new_services() {
  local row class dst how u post opts
  for row in "${MH_CHANGED[@]}"; do
    IFS='|' read -r class dst how <<< "$row"
    [[ "$class" == "unit" && "$how" == "absent" && "$dst" == *.service ]] || continue
    [[ "$(dirname "$dst")" == "$SYSTEMD_UNIT_DIR" && "$dst" != *@.service ]] || continue
    opts="$(mh_entry_opts "$dst")"
    [[ "$(mh_opt "$opts" enable)" == "new" ]] || continue
    mh_existed_before "$dst" && continue
    u="$(basename "$dst")"
    mh_note_unit "$u"
    MH_ENABLED_BY_US+=("$u")
    post="enable failed"
    if systemctl enable --now --quiet "$u" && post="$(wait_unit_active "$u" "$SIDECAR_ACTIVE_WAIT")"; then
      log "  ${u}: new — enabled + started (a first install; its feature is on)"
    else
      systemctl disable --now --quiet "$u" >/dev/null 2>&1 || true
      MH_ENABLE_FAILED+=("$u")
      warn "  ${u}: installed but did not start (${post}) — disabled again, the deploy goes on (it never ran on this host); see journalctl -u ${u}"
    fi
  done
  return 0
}

# A drop-in of the sshd_config next to SSHD_CONFIG (a retired one needs an ssh reload).
mh_is_sshd_dropin() { [[ "$1" == "$(dirname "$SSHD_CONFIG")/sshd_config.d/"* ]]; }

# Class resolved: does the host resolve names after the drop-in changed? Retried once
# a second, within RESOLVED_PROBE_WAIT seconds of WALL time: against DNS servers that
# do not answer, one getent blocks through the resolver's own retries (timeout x
# attempts x servers), so every lookup runs under `timeout` with what is left of the
# deadline, and the attempts are counted too. Prints one line either way.
resolved_lookup_status() {
  local i left start="$SECONDS"
  local -a bound=()
  for (( i = 0; i <= RESOLVED_PROBE_WAIT; i++ )); do
    left=$(( RESOLVED_PROBE_WAIT - (SECONDS - start) ))
    if (( left <= 0 )); then
      (( i == 0 )) || break
      left=1   # RESOLVED_PROBE_WAIT=0: one bounded attempt, as before
    fi
    bound=()
    if command -v timeout >/dev/null 2>&1; then bound=(timeout --kill-after=1 "$left"); fi
    if "${bound[@]}" getent ahosts "$RESOLVED_PROBE_HOST" >/dev/null 2>&1; then
      echo "getent ahosts ${RESOLVED_PROBE_HOST}: resolves (after $(( SECONDS - start ))s)"
      return 0
    fi
    if (( i < RESOLVED_PROBE_WAIT )); then sleep 1; fi
  done
  echo "getent ahosts ${RESOLVED_PROBE_HOST} found nothing within ${RESOLVED_PROBE_WAIT}s"
  return 1
}

# Does <port> answer with an SSH banner on one of the addresses `ss -tln` ($2) shows
# it listening on? A listener alone proves nothing under socket activation: systemd
# holds the socket, and an sshd that was started with the OLD sockets never accepts
# on it. Wildcard addresses are probed on 127.0.0.1. No `timeout` = cannot probe.
SSH_BANNER_TIMEOUT="${SSH_BANNER_TIMEOUT:-5}"
ssh_banner_ok() {
  local addr a banner
  command -v timeout >/dev/null 2>&1 || return 0
  while IFS= read -r addr; do
    case "$addr" in
      ""|"*"|0.0.0.0|"[::]") a="127.0.0.1" ;;
      "["*"]")              a="${addr#[}"; a="${a%]}" ;;
      *)                    a="$addr" ;;
    esac
    # shellcheck disable=SC2016  # expanded by the inner bash, from its own arguments
    banner="$(timeout "$SSH_BANNER_TIMEOUT" bash -c 'exec 3<>"/dev/tcp/$0/$1" && head -c 4 <&3' "$a" "$1" 2>/dev/null || true)"
    if [[ "$banner" == "SSH-" ]]; then return 0; fi
  done < <(printf '%s\n' "$2" | awk -v p="$1" '{ n = split($4, f, ":"); if (f[n] == p) { a = $4; sub(":" p "$", "", a); print a } }')
  return 1
}

# Probe for wait_for_listen: prints one line for every port that does not listen,
# or listens without answering SSH.
ssh_missing_ports() {
  local listening p
  listening="$(ss -tln 2>/dev/null || true)"
  for p in "$@"; do
    # grep reads to EOF (output discarded): no SIGPIPE on the printf under pipefail.
    if ! printf '%s\n' "$listening" | grep -E ":${p}[[:space:]]" >/dev/null; then
      printf ':%s\n' "$p"
    elif ! ssh_banner_ok "$p" "$listening"; then
      printf ':%s (listening, but no SSH banner)\n' "$p"
    fi
  done
  return 0
}

# Is ssh reachable after a change? The unit holding the socket must be active —
# ssh.socket where it is active (socket activation: ssh.service may legitimately be
# idle), ssh.service otherwise — and every port it should hold must be listening.
ssh_alive_status() {
  local sock svc holder
  local -a ports=()
  sock="$(systemctl is-active "$SSH_SOCKET_UNIT" 2>/dev/null || true)"
  svc="$(systemctl is-active "$SSH_UNIT" 2>/dev/null || true)"
  if [[ "$sock" == "active" ]]; then
    holder="$SSH_SOCKET_UNIT"
    readarray -t ports < <(systemctl cat "$SSH_SOCKET_UNIT" 2>/dev/null | ssh_listen_ports || true)
  elif [[ "$svc" == "active" ]]; then
    holder="$SSH_UNIT"
    sshd_privsep_dir
    readarray -t ports < <(sshd -T -f "$SSHD_CONFIG" 2>/dev/null | awk '$1 == "port" { print $2 }' || true)
  else
    echo "neither ${SSH_SOCKET_UNIT} nor ${SSH_UNIT} is active (${sock:-unknown} / ${svc:-unknown})"
    return 1
  fi
  (( ${#ports[@]} > 0 )) || ports=(22)
  if ! command -v ss >/dev/null 2>&1; then echo "${holder} active; listening state UNKNOWN (ss not found)"; return 0; fi
  if wait_for_listen "$SSH_LISTEN_WAIT" 1 ssh_missing_ports "${ports[@]}"; then
    echo "${holder} active, listening on :${ports[*]} and answering SSH"
    return 0
  fi
  echo "${holder} active, but NOT listening on ${LISTEN_MISSING//$'\n'/ } after ${SSH_LISTEN_WAIT}s"
  return 1
}

# Phase 2, after an ssh entry changed (only reachable with ALLOW_SSH_CHANGE=1 for a
# drift): sshd -t on the live config, daemon-reload + restart ssh.socket for a
# ListenStream change, reload ssh for an sshd_config change, then ssh_alive_status.
# Any failure rolls the deploy back, which restores the files and re-applies them.
mh_ssh_apply() {
  local d sock=0 conf=0 out msg svc
  for d in "$@"; do if [[ "$d" == *.socket.d/* ]]; then sock=1; else conf=1; fi; done
  sshd_privsep_dir
  out="$(sshd -t -f "$SSHD_CONFIG" 2>&1)" || rollback_now "sshd -t fails on the installed ssh configuration: ${out}"
  svc="$(systemctl is-active "$SSH_UNIT" 2>/dev/null || true)"
  if (( sock )); then
    systemctl daemon-reload || rollback_now "daemon-reload failed after the ssh.socket change"
    log "  restarting ${SSH_SOCKET_UNIT} (ListenStream changed)"
    systemctl restart "$SSH_SOCKET_UNIT" || rollback_now "systemctl restart ${SSH_SOCKET_UNIT} failed after the ListenStream change"
    # A running sshd keeps the listening sockets it was handed when it started
    # (Accept=no): a new socket alone would leave it on the OLD port. Restart it so
    # it takes the new ones; it also reads any sshd_config change. Open sessions
    # survive (Debian's ssh.service runs with KillMode=process).
    if [[ "$svc" == "active" ]]; then
      log "  restarting ${SSH_UNIT} so the running sshd takes the new sockets (open sessions are kept)"
      systemctl restart "$SSH_UNIT" || rollback_now "systemctl restart ${SSH_UNIT} failed after the ListenStream change"
      conf=0
    fi
  fi
  if (( conf )); then
    if [[ "$(systemctl is-active "$SSH_UNIT" 2>/dev/null || true)" == "active" ]]; then
      log "  reloading ${SSH_UNIT} (sshd configuration changed; open sessions are kept)"
      systemctl reload "$SSH_UNIT" || rollback_now "systemctl reload ${SSH_UNIT} failed after the sshd_config change"
    else
      log "  ${SSH_UNIT} is not running (socket-activated) — the next connection reads the new config"
    fi
  fi
  msg="$(ssh_alive_status)" || rollback_now "ssh check failed after the change: ${msg}"
  log "  ssh: ${msg}"
  if [[ -n "$SSH_PLAN_LISTEN" ]]; then
    msg="$(ssh_port_exact_status)" || rollback_now "ssh port check failed after the change: ${msg}"
    log "  ssh port: ${msg}"
  fi
}

# The SSH port plan's post-check, both phases: ssh.socket is active and holds EXACTLY
# the planned ports (SSH_PLAN_LISTEN — `systemctl show -p Listen`, what systemd really
# loaded), and no port the step removed (SSH_PLAN_CURRENT minus the plan) still
# listens. That every planned port listens and answers SSH is ssh_alive_status's.
ssh_port_exact_status() {
  local have want p listening
  local -a removed=()
  want="$(printf '%s\n' "${SSH_PLAN_LISTEN//,/$'\n'}" | sort -n -u | xargs)"
  if [[ "$(systemctl is-active "$SSH_SOCKET_UNIT" 2>/dev/null || true)" != "active" ]]; then
    echo "${SSH_SOCKET_UNIT} is not active — the SSH port plan needs it"; return 1
  fi
  have="$( { systemctl show -p Listen "$SSH_SOCKET_UNIT" 2>/dev/null || true; } \
            | sed -n 's/^Listen=.*:\([0-9]\{1,5\}\) (Stream)$/\1/p' | sort -n -u | xargs)"
  if [[ "$have" != "$want" ]]; then
    echo "${SSH_SOCKET_UNIT} listens on ${have:-nothing}, the plan wants exactly ${want}"; return 1
  fi
  for p in ${SSH_PLAN_CURRENT//,/ }; do
    [[ ",${SSH_PLAN_LISTEN}," == *",${p},"* ]] || removed+=("$p")
  done
  if (( ${#removed[@]} > 0 )) && command -v ss >/dev/null 2>&1; then
    listening="$(ss -tln 2>/dev/null || true)"
    for p in "${removed[@]}"; do
      # grep reads to EOF (output discarded): no SIGPIPE on the printf under pipefail.
      if printf '%s\n' "$listening" | grep -E ":${p}[[:space:]]" >/dev/null; then
        echo "port ${p} still listens although this step removed it from ${SSH_SOCKET_UNIT}"; return 1
      fi
    done
  fi
  echo "${SSH_SOCKET_UNIT} holds exactly ${want}${removed[*]:+; ${removed[*]} no longer listens}"
}

# Runtime values of a sysctl file's keys before Phase 2 applies it (first one wins).
mh_note_sysctl() {
  local key
  while IFS= read -r key; do
    [[ -n "${MH_SYSCTL_PRE[$key]+x}" ]] && continue
    MH_SYSCTL_PRE["$key"]="$(sysctl -n "$key" 2>/dev/null || true)"
    MH_SYSCTL_ORDER+=("$key")
  done < <(mh_sysctl_keys "$1")
}

# Phase 2, class pristine: put the verified package default (MH_SRCPATH) at MH_DST
# atomically — a temporary file in the same directory, mode/owner from the entry, then
# mv. A failure removes the temporary file and returns 1 (the caller rolls back).
mh_pristine_install() {
  local dir tmp
  mh_selftest_fence "$MH_DST"
  dir="$(dirname "$MH_DST")"
  if [[ ! -d "$dir" ]]; then
    install -d -m 0755 -o root -g root "$dir" || return 1
    MH_CREATED_DIRS+=("$dir")
  fi
  tmp="$(mktemp "${dir}/.$(basename "$MH_DST").vpn-bot-pristine.XXXXXX")" || return 1
  if cp "$MH_SRCPATH" "$tmp" && chown "$MH_OWNER" "$tmp" && chmod "$MH_MODE" "$tmp" && mv -f "$tmp" "$MH_DST"; then
    return 0
  fi
  rm -f "$tmp"
  return 1
}

# Phase 2, both roles: install, repair and retire every entry of this role from the
# checkout ($APP_DIR, after the reset), run each class's post-action once for the
# files that actually changed, then rescan — nothing may still be absent, drifted or
# present. Every path was staged by stage_host_paths before the first mutation.
# Traps are armed: each mutation routes its own failure through rollback_now (ERR
# is not inherited by functions).
install_managed_host_files() {
  local entry row class dst how dir t u out units=0 journald=0 resolved=0 msg
  local -a timers=() sysctl_files=() ssh_changed=() bad=() masked=()
  log "host files (MANAGED_HOST_FILES, role ${NODE_ROLE:-main}): installing / repairing / retiring from the checkout"
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" ]] || continue
    mh_entry_state "$APP_DIR"
    case "$MH_STATE" in
      synced)    log "  ${MH_DST}: in sync" ;;
      gone)      log "  ${MH_DST}: retired, already gone" ;;
      gated-off) log "  ${MH_DST}: skipped (${MH_DETAIL})" ;;
      cannot-restore|cannot-apply) warn "  ${MH_DST}: ${MH_DETAIL} — left as it is" ;;
      cannot-render)
        rollback_now "${MH_DST}: ${MH_DETAIL} (Phase 1 should have stopped here)" ;;
      legacy-drift)
        warn "  ${MH_DST}: ${MH_DETAIL} — left exactly as it is (ALLOW_UNIT_DRIFT=1)"
        continue ;;
      gate-unit-mismatch|mask-conflict)
        rollback_now "${MH_DST}: ${MH_DETAIL} (Phase 1 should have stopped here)" ;;
      masked)    log "  ${MH_DST}: masked (in sync)" ;;
      unmasked)
        # What `systemctl mask` writes, written here so the path is the entry's dst
        # (staged, fenced in the selftest, removed again by the rollback).
        mh_selftest_fence "$MH_DST"
        mh_note_unit "$(basename "$MH_DST")"
        ln -s /dev/null "$MH_DST" || rollback_now "cannot mask $(basename "$MH_DST") (ln -s /dev/null ${MH_DST})"
        MH_CHANGED+=("masked|${MH_DST}|masked")
        log "  ${MH_DST}: masked (-> /dev/null; was ${MH_DETAIL#* is })" ;;
      meta)
        mh_selftest_fence "$MH_DST"
        chown "$MH_OWNER" "$MH_DST" || rollback_now "chown ${MH_OWNER} ${MH_DST} failed"
        chmod "$MH_MODE" "$MH_DST" || rollback_now "chmod ${MH_MODE} ${MH_DST} failed"
        MH_CHANGED+=("${MH_CLASS}|${MH_DST}|meta")
        log "  ${MH_DST}: mode/owner set to ${MH_MODE} ${MH_OWNER} (content was in sync)" ;;
      present)
        mh_selftest_fence "$MH_DST"
        if mh_is_unit_file "$MH_DST"; then
          u="$(basename "$MH_DST")"
          mh_note_unit "$u"
          systemctl disable --now --quiet "$u" || rollback_now "systemctl disable --now ${u} failed while retiring ${MH_DST}"
        fi
        rm -f "$MH_DST" || rollback_now "cannot remove the retired ${MH_DST}"
        MH_CHANGED+=("absent|${MH_DST}|removed")
        log "  ${MH_DST}: retired — removed (backed up in ${ARCHIVE:-the stage})" ;;
      absent|drift|rename)
        if [[ "$MH_CLASS" == "pristine" ]]; then
          # No ALLOW_SSH_CHANGE for sshd_config: Phase 1 proved the effect unchanged.
          mh_pristine_install || rollback_now "failed to restore the package default of ${MH_DST}"
          MH_CHANGED+=("pristine|${MH_DST}|${MH_STATE}")
          log "  ${MH_DST}: ${MH_STATE} -> the package default restored (${MH_PRISTINE_HOW[$MH_DST]:-verified}; ${MH_MODE} ${MH_OWNER})"
          continue
        fi
        if [[ "$MH_CLASS" == "ssh" && "$MH_STATE" == "drift" && "$ALLOW_SSH_CHANGE" != "1" && -z "${MH_SSH_STEP[$MH_DST]:-}" ]]; then
          rollback_now "${MH_DST}: ssh drift without ALLOW_SSH_CHANGE=1 (Phase 1 should have stopped here)"
        fi
        mh_selftest_fence "$MH_DST"
        dir="$(dirname "$MH_DST")"
        if [[ ! -d "$dir" ]]; then
          install -d -m 0755 -o root -g root "$dir" || rollback_now "cannot create ${dir}"
          MH_CREATED_DIRS+=("$dir")
        fi
        if [[ "$MH_CLASS" == "unit" && "$MH_DST" == *.timer ]]; then mh_note_unit "$(basename "$MH_DST")"; fi
        # The pre-deploy state of every unit this change may restart (mh_restart_changed_units).
        while IFS= read -r u; do mh_note_unit "$u"; done < <(mh_restart_units "$MH_CLASS" "$MH_DST" "$MH_OPTS")
        if [[ "$MH_CLASS" == "sysctl" ]]; then mh_note_sysctl "$MH_SRCPATH"; fi
        mh_install_atomic "$MH_SRCPATH" "$MH_DST" "$MH_MODE" "$MH_OWNER" \
          || rollback_now "failed to install ${MH_SRCPATH} to ${MH_DST}"
        MH_CHANGED+=("${MH_CLASS}|${MH_DST}|${MH_STATE}")
        if [[ "$MH_CLASS" == "danted" ]]; then
          log "  ${MH_DST}: the rules between its markers are ${MH_SRC}'s now, the rest is as it was"
        else
          log "  ${MH_DST}: ${MH_STATE} -> installed from ${MH_SRC} (${MH_MODE} ${MH_OWNER})"
        fi ;;
      *)
        rollback_now "${MH_DST}: unexpected host-file state '${MH_STATE}'" ;;
    esac
    if [[ "$MH_LEGACY_STATE" == "equal" ]]; then
      mh_selftest_fence "$MH_LEGACY"
      rm -f "$MH_LEGACY" || rollback_now "cannot remove the legacy name ${MH_LEGACY}"
      MH_CHANGED+=("${MH_CLASS}|${MH_LEGACY}|removed-legacy")
      log "  ${MH_LEGACY}: legacy name removed (same content now lives at ${MH_DST}; nothing restarted)"
    fi
  done

  for row in "${MH_CHANGED[@]}"; do
    IFS='|' read -r class dst how <<< "$row"
    [[ "$how" == "meta" ]] && continue
    case "$class" in
      unit)
        units=1
        if [[ "$dst" == *.timer && "$how" != "removed-legacy" ]]; then timers+=("$dst"); fi
        u="$(dropin_unit "$dst")"
        if [[ -n "$u" ]]; then log "  ${dst}: takes effect at the next restart of ${u} (not restarted by the deploy)"; fi ;;
      absent)
        if mh_is_unit_file "$dst"; then units=1; fi
        # A running sshd keeps a removed drop-in's setting until it is reloaded.
        if mh_is_sshd_dropin "$dst"; then ssh_changed+=("$dst"); fi ;;
      sysctl)    sysctl_files+=("$dst") ;;
      journald)  journald=1 ;;
      resolved)  resolved=1 ;;
      ssh)       ssh_changed+=("$dst") ;;
      networkd)  log "  ${dst}: takes effect at the next systemd-networkd restart (not restarted by the deploy)" ;;
      masked)    units=1; masked+=("$(basename "$dst")") ;;
      logrotate) log "  ${dst}: logrotate reads it on its next run" ;;
      plain)     log "  ${dst}: installed verbatim (nothing reloaded)" ;;
      pristine)
        case "$(mh_pristine_family "$dst")" in
          journald) journald=1 ;;
          resolved) resolved=1 ;;
          ssh)      ssh_changed+=("$dst") ;;
          *)        log "  ${dst}: package default restored; its effect was proven unchanged — nothing to apply" ;;
        esac ;;
    esac
  done
  if (( units )); then
    systemctl daemon-reload || rollback_now "systemctl daemon-reload failed after the host unit changes"
  fi
  # A mask does not stop a running unit: stop the ones that ran (a masked unit cannot
  # be started again, by hand or by a dependency).
  for u in "${masked[@]}"; do
    if [[ "${MH_UNIT_PRE_ACTIVE[$u]:-}" == "active" ]]; then
      systemctl stop "$u" || rollback_now "systemctl stop ${u} failed after masking it"
      log "  ${u}: masked and stopped (it was running)"
    else
      log "  ${u}: masked (was ${MH_UNIT_PRE_ACTIVE[$u]:-inactive} — nothing to stop)"
    fi
  done
  for t in "${timers[@]}"; do
    u="$(basename "$t")"
    # enable --now only when it was enabled before, or the file did not exist: a
    # timer the operator disabled stays disabled. Never the service: the deploy does
    # not run a timer's job itself (even-day-reboot.service reboots the host).
    if [[ "${MH_UNIT_PRE_ENABLED[$u]:-}" == "enabled" ]] || ! mh_existed_before "$t"; then
      if [[ "${MH_UNIT_PRE_ENABLED[$u]:-}" != "enabled" ]]; then MH_ENABLED_BY_US+=("$u"); fi
      systemctl enable --now --quiet "$u" || rollback_now "systemctl enable --now ${u} failed"
      log "  ${u}: enabled + started (was ${MH_UNIT_PRE_ENABLED[$u]:-not installed})"
    else
      log "  ${u}: was ${MH_UNIT_PRE_ENABLED[$u]:-not enabled} before — left so"
    fi
  done
  mh_restart_changed_units
  for t in "${sysctl_files[@]}"; do
    out="$(sysctl -e -p "$t" 2>&1)" || rollback_now "sysctl -e -p ${t} failed: ${out}"
    log "  sysctl -e -p ${t}: applied"
  done
  if (( journald )); then
    systemctl restart systemd-journald || rollback_now "systemctl restart systemd-journald failed after the journald configuration change"
    log "  systemd-journald restarted (its configuration changed)"
  fi
  if (( resolved )); then
    systemctl try-reload-or-restart "$RESOLVED_UNIT" \
      || rollback_now "systemctl try-reload-or-restart ${RESOLVED_UNIT} failed after the drop-in change"
    log "  ${RESOLVED_UNIT} reloaded (its configuration changed)"
    msg="$(resolved_lookup_status)" || rollback_now "name resolution fails after the ${RESOLVED_UNIT} drop-in change: ${msg}"
    log "  ${msg}"
  fi
  if (( ${#ssh_changed[@]} > 0 )); then mh_ssh_apply "${ssh_changed[@]}"; fi

  while IFS='|' read -r dst _ class msg _; do
    case "$msg" in absent|drift|meta|rename|present|unmasked|mask-conflict) bad+=("${dst} (${msg})") ;; esac
  done < <(scan_managed_host_files "$APP_DIR")
  (( ${#bad[@]} == 0 )) || rollback_now "host files still not as the checkout says after the install: ${bad[*]}"
  log "host files: $(host_files_summary)"
}

host_files_summary() {
  local row n=0 r=0 m=0 p=0 k=0
  for row in "${MH_CHANGED[@]}"; do
    case "${row##*|}" in
      meta) m=$(( m + 1 )) ;;
      removed|removed-legacy) r=$(( r + 1 )) ;;
      masked) k=$(( k + 1 )) ;;
      *) if [[ "$row" == pristine\|* ]]; then p=$(( p + 1 )); else n=$(( n + 1 )); fi ;;
    esac
  done
  if (( n + r + m + p + k == 0 )); then echo "all in sync, nothing changed"; return 0; fi
  printf '%s installed, %s removed, %s mode/owner fixed' "$n" "$r" "$m"
  if (( p > 0 )); then printf ', %s restored to the package default' "$p"; fi
  if (( k > 0 )); then printf ', %s unit(s) masked' "$k"; fi
  printf '\n'
}

# --- rollback ---------------------------------------------------------------------
# The host-file part of BOTH rollbacks. Rollback context (set +e, never stops):
# prints one report line per step.
#   1. undo the enables this run made while the unit files are still on disk, so no
#      dangling .wants link survives a unit file the restore removes;
#   2. restore_host_paths — every staged path back, or removed if it was not there;
#   3. re-apply what the restored files configure: daemon-reload, the pre-deploy
#      enable/active state of every unit touched, the pre-deploy runtime value of
#      every sysctl key applied, journald, and ssh — sshd -t on the RESTORED config
#      first; if that fails ssh is NOT reloaded or restarted (loud FAIL instead).
# Rollback: a unit the deploy restarted on a changed file (mh_restart_changed_units) or
# on a refreshed helper (install_out_of_repo_helpers) still runs the new one — restart it
# on the restored file, once the restore and the daemon-reload are done.
mh_rollback_restart() {
  local u
  local -A done_=()
  for u in "${MH_RESTARTED[@]}"; do
    [[ -z "${done_[$u]:-}" ]] || continue
    done_[$u]=1
    if [[ "$(systemctl is-active "$u" 2>/dev/null || true)" == "active" ]]; then
      systemctl restart "$u"; echo "restart ${u} (the deploy restarted it on its new file; now on the restored one): rc=$?"
    else
      systemctl start "$u"; echo "start ${u} (the deploy restarted it on its new file; active before the deploy): rc=$?"
    fi
  done
  return 0
}

host_files_rollback() {
  local u row class dst how reload=0 journald=0 resolved=0 sock=0 conf=0 k now out rc d
  for u in "${MH_ENABLED_BY_US[@]}"; do
    systemctl disable --now --quiet "$u" >/dev/null 2>&1
    echo "disable --now ${u} (enabled by this deploy): rc=$?"
  done
  restore_host_paths
  ssh_port_rollback
  ufw_rollback
  # Only helpers changed (install_out_of_repo_helpers): restore done, restart what ran them.
  if (( ${#MH_CHANGED[@]} == 0 )); then mh_rollback_restart; return 0; fi
  for row in "${MH_CHANGED[@]}"; do
    IFS='|' read -r class dst how <<< "$row"
    [[ "$how" == "meta" ]] && continue
    case "$class" in
      unit|masked) reload=1 ;;
      absent)
        if mh_is_unit_file "$dst"; then reload=1; fi
        if mh_is_sshd_dropin "$dst"; then conf=1; fi ;;
      journald) journald=1 ;;
      resolved) resolved=1 ;;
      ssh) if [[ "$dst" == *.socket.d/* ]]; then sock=1; reload=1; else conf=1; fi ;;
      pristine)
        case "$(mh_pristine_family "$dst")" in
          journald) journald=1 ;;
          resolved) resolved=1 ;;
          ssh)      conf=1 ;;
        esac ;;
    esac
  done
  if (( reload )); then systemctl daemon-reload; echo "daemon-reload (host files): rc=$?"; fi
  for u in "${MH_UNITS_TOUCHED[@]}"; do
    # A unit this deploy masked has its file elsewhere (/usr/lib): the restore removed
    # only the mask, so its pre-deploy state is put back like any other unit's.
    if [[ ! -e "${SYSTEMD_UNIT_DIR}/${u}" ]] && ! mh_masked_by_us "$u"; then
      echo "${u}: no unit file of the deploy after the restore (none, or the package's own)"; continue
    fi
    now="$(systemctl is-enabled "$u" 2>/dev/null || true)"
    if [[ "${MH_UNIT_PRE_ENABLED[$u]}" == "enabled" && "$now" != "enabled" ]]; then
      systemctl enable --quiet "$u"; echo "enable ${u} (enabled before the deploy): rc=$?"
    elif [[ "${MH_UNIT_PRE_ENABLED[$u]}" != "enabled" && "$now" == "enabled" ]]; then
      systemctl disable --quiet "$u"; echo "disable ${u} (${MH_UNIT_PRE_ENABLED[$u]:-not enabled} before the deploy): rc=$?"
    fi
    now="$(systemctl is-active "$u" 2>/dev/null || true)"
    if [[ "${MH_UNIT_PRE_ACTIVE[$u]}" == "active" && "$now" != "active" ]]; then
      systemctl start "$u"; echo "start ${u} (active before the deploy): rc=$?"
    elif [[ "${MH_UNIT_PRE_ACTIVE[$u]}" != "active" && "$now" == "active" ]]; then
      systemctl stop "$u"; echo "stop ${u} (${MH_UNIT_PRE_ACTIVE[$u]:-inactive} before the deploy): rc=$?"
    fi
  done
  mh_rollback_restart
  for k in "${MH_SYSCTL_ORDER[@]}"; do
    if [[ -n "${MH_SYSCTL_PRE[$k]}" ]]; then
      relay_restore_sysctl "$k" "${MH_SYSCTL_PRE[$k]}"
    else
      echo "${k} unreadable before the deploy (module not loaded) — left as it is"
    fi
  done
  if (( journald )); then systemctl restart systemd-journald; echo "restart systemd-journald (configuration restored): rc=$?"; fi
  if (( resolved )); then
    systemctl try-reload-or-restart "$RESOLVED_UNIT"; echo "try-reload-or-restart ${RESOLVED_UNIT} (configuration restored): rc=$?"
  fi
  if (( sock || conf )); then
    sshd_privsep_dir
    out="$(sshd -t -f "$SSHD_CONFIG" 2>&1)" && rc=0 || rc=$?
    if (( rc != 0 )); then
      echo "sshd -t on the RESTORED ssh config FAILED (rc=${rc}: ${out//$'\n'/; }) — ssh NOT reloaded or restarted — MANUAL ACTION REQUIRED, keep your session open"
    else
      echo "sshd -t on the restored ssh config: ok"
      if (( sock )); then
        systemctl restart "$SSH_SOCKET_UNIT"; echo "restart ${SSH_SOCKET_UNIT} (ListenStream restored): rc=$?"
        # The running sshd still holds the sockets of the failed change (see mh_ssh_apply).
        if [[ "$(systemctl is-active "$SSH_UNIT" 2>/dev/null || true)" == "active" ]]; then
          systemctl restart "$SSH_UNIT"; echo "restart ${SSH_UNIT} (takes the restored sockets): rc=$?"
          conf=0
        fi
      fi
      if (( conf )); then
        if [[ "$(systemctl is-active "$SSH_UNIT" 2>/dev/null || true)" == "active" ]]; then
          systemctl reload "$SSH_UNIT"; echo "reload ${SSH_UNIT} (sshd configuration restored): rc=$?"
        else
          echo "${SSH_UNIT} not running (socket-activated) — the next connection reads the restored config"
        fi
      fi
    fi
  fi
  for d in "${MH_CREATED_DIRS[@]}"; do
    if [[ -d "$d" && -z "$(ls -A "$d" 2>/dev/null)" ]]; then rmdir "$d"; echo "remove ${d} (created by this deploy, empty again): rc=$?"; fi
  done
}

# --------------------------------------------------------------------------- #
# Host invariants — scripts/vpn-bot-host-check (see HOST INVARIANTS at the top)
# --------------------------------------------------------------------------- #
# This role's MANAGED_HOST_FILES entries with their gates evaluated HERE, the way
# every other host-file step sees them: open entries and retired ones.
# A render=ssh-port entry goes with the copy rendered from checkout <root> for the SSH
# port plan as its (absolute) src: the check overlays and reads what Phase 2 installs. A
# danted.conf left as it is (cannot-apply) is not passed at all: that WARN is said
# above, and a MISMATCH here would stop the deploy or roll it back over it.
hc_registry_lines() {
  local entry rendered
  for entry in "${MANAGED_HOST_FILES[@]}"; do
    mh_parse "$entry"
    [[ "$MH_ROLE" == "${NODE_ROLE:-main}" ]] || continue
    if [[ "$MH_CLASS" != "absent" ]] && ! mh_gate_open "$MH_OPTS"; then continue; fi
    if [[ "$(mh_opt "$MH_OPTS" render)" == "ssh-port" ]] \
       && rendered="$(mh_render_src "${1:-$APP_DIR}" "$MH_SRC" "$SSH_PLAN_LISTEN")"; then
      entry="${rendered}|${MH_DST}|${MH_MODE}|${MH_OWNER}|${MH_CLASS}|${MH_ROLE}|${MH_OPTS}"
    elif [[ "$(mh_opt "$MH_OPTS" render)" == "service-env" ]] \
         && rendered="$(mh_render_service_env "${1:-$APP_DIR}" "$MH_SRC")"; then
      entry="${rendered}|${MH_DST}|${MH_MODE}|${MH_OWNER}|${MH_CLASS}|${MH_ROLE}|${MH_OPTS}"
    elif [[ "$(mh_opt "$MH_OPTS" render)" == "reboot-offset" ]] \
         && rendered="$(mh_render_reboot_offset "${1:-$APP_DIR}" "$MH_SRC")"; then
      entry="${rendered}|${MH_DST}|${MH_MODE}|${MH_OWNER}|${MH_CLASS}|${MH_ROLE}|${MH_OPTS}"
    elif [[ "$(mh_opt "$MH_OPTS" render)" == "danted" ]]; then
      rendered="$(mh_render_danted "${1:-$APP_DIR}" "$MH_SRC" "$MH_DST")" || continue
      entry="${rendered}|${MH_DST}|${MH_MODE}|${MH_OWNER}|${MH_CLASS}|${MH_ROLE}|${MH_OPTS}"
    fi
    printf '%s\n' "$entry"
  done
}

# The pristine files Phase 2 restores (Phase 1 rows absent/drift), as "<dst>|<copy>":
# the host check overlays each with its package default and proves the effect.
hc_pristine_restores() {
  local row dst src class state
  for row in "${MH_ROWS[@]}"; do
    IFS='|' read -r dst src class state _ <<< "$row"
    if [[ "$class" == "pristine" ]] && [[ "$state" == "absent" || "$state" == "drift" ]]; then
      printf '%s|%s\n' "$dst" "$src"
    fi
  done
}

# <path> as the host check names it: without HOST_CHECK_ROOT (tests read a fake root).
hc_logical() {
  local p="$1"
  if [[ -n "$HOST_CHECK_ROOT" && "$p" == "${HOST_CHECK_ROOT%/}/"* ]]; then p="${p#"${HOST_CHECK_ROOT%/}"}"; fi
  printf '%s' "$p"
}

# Run the check from checkout <root>; phase1 = --pre-install (with --pristine for every
# package default Phase 2 restores), nothing written; phase2 = the installed host,
# HOST_CHECK_STATE written. Fills HC_ROWS, HC_SUMMARY, HC_RC (2+ = it could not judge
# the host, 4 = only the state file failed). The output is read line by line as data:
# never evaluated.
host_invariants_run() {
  local root="${1%/}" phase="$2" bin reg err out rc line pr
  local -a args=()
  HC_ROWS=(); HC_SUMMARY=""; HC_PHASE="$phase"; HC_RC=""
  bin="${HOST_CHECK_BIN:-${root}/scripts/vpn-bot-host-check}"
  # A `case`, not an `if` on DEPLOY_SELFTEST: that line marks the seam for the tests.
  case "${DEPLOY_SELFTEST:-0}" in
    1)
      [[ -n "$HOST_CHECK_ROOT" ]] || die "DEPLOY_SELFTEST: HOST_CHECK_ROOT is empty — the host check would read the real host"
      if [[ "$phase" == phase2 ]]; then mh_selftest_fence "$HOST_CHECK_STATE"; fi ;;
  esac
  reg="$(mktemp)" || { HC_RC=3; return 0; }
  err="$(mktemp)" || { rm -f "$reg"; HC_RC=3; return 0; }
  hc_registry_lines "$root" > "$reg"
  args=(--repo "$root" --role "${NODE_ROLE:-main}" --registry "$reg" --env "$ENV_FILE")
  if [[ -n "$HOST_CHECK_ROOT" ]]; then args+=(--root "$HOST_CHECK_ROOT"); fi
  if [[ "$phase" == phase1 ]]; then
    args+=(--pre-install --no-state)
    while IFS= read -r pr; do
      if [[ -n "$pr" ]]; then args+=(--pristine "${pr%%|*}=${pr#*|}"); fi
    done < <(hc_pristine_restores)
  else
    args+=(--state "$HOST_CHECK_STATE")
  fi
  # Through bash, like the relay helper in Phase 1: a noexec worktree cannot stop it.
  out="$(bash "$bin" "${args[@]}" 2>"$err")" && rc=0 || rc=$?
  while IFS= read -r line; do
    if [[ -n "$line" ]]; then warn "  host check: ${line}"; fi
  done < "$err"
  rm -f "$reg" "$err"
  while IFS= read -r line; do
    case "$line" in
      SUMMARY\|*) HC_SUMMARY="$line" ;;
      BEATEN\|*|MISMATCH\|*|LATENT\|*|ACCEPTED\|*|WARN\|*|PENDING\|*|INFO\|*|OK\|*) HC_ROWS+=("$line") ;;
    esac
  done <<< "$out"
  HC_RC="$rc"
  # Exit 0/1 without a SUMMARY line means it did not get to the end.
  if [[ -z "$HC_SUMMARY" ]] && (( rc < 2 )); then HC_RC=3; fi
  return 0
}

# FAIL | WARN | INFO | OK for one row. FAIL in Phase 1: BEATEN, MISMATCH, and a
# LATENT on an sshd auth key (an accepted one arrives as ACCEPTED). In Phase 2 a
# LATENT never fails: only BEATEN/MISMATCH roll back.
hc_severity() {
  local v fam key k
  IFS='|' read -r v fam key _ <<< "$1"
  case "$v" in
    BEATEN|MISMATCH) echo FAIL ;;
    LATENT)
      if [[ "$HC_PHASE" == phase1 && "$fam" == sshd ]]; then
        for k in "${HOST_CHECK_SSHD_AUTH_KEYS[@]}"; do
          if [[ "$key" == "$k" ]]; then echo FAIL; return 0; fi
        done
      fi
      echo WARN ;;
    WARN) echo WARN ;;
    OK)   echo OK ;;
    *)    echo INFO ;;
  esac
}

hc_row_text() {   # $1 severity, $2 row
  local v fam key path text
  IFS='|' read -r v fam key path text <<< "$2"
  printf '%-4s %-8s %s %s — %s' "$1" "$v" "$fam" "$key" "$text"
  if [[ -n "$path" && "$path" != "-" && "$text" != *"$path"* ]]; then printf ' [%s]' "$path"; fi
}

# The FAIL findings of Phase 1 in one line, for the die message: «. Fatal: BEATEN sshd
# passwordauthentication: <text>; …» (at most HC_BRIEF_MAX, each capped). An agent older
# than the step markers forwards only deploy.sh's last FAIL line (he2: v3.2.0 showed
# «2 fatal finding(s)» and nothing else); the findings in that line reach the bot all
# the same (services/deploy_result.py findings_from_text reads them back).
HC_BRIEF_MAX=4
hc_fatal_brief() {   # $@: the FAIL rows (and «pristine|<dst>» for a missing effect proof)
  local row v fam key path text item out="" n=0
  for row in "$@"; do
    n=$(( n + 1 ))
    (( n <= HC_BRIEF_MAX )) || continue
    IFS='|' read -r v fam key path text <<< "$row"
    if [[ "$v" == pristine ]]; then
      item="MISMATCH pristine ${fam}: no effect proof for restoring its package default"
    else
      item="${v} ${fam} ${key}: ${text}"
      if [[ -n "$path" && "$path" != "-" && "$text" != *"$path"* ]]; then item+=" [${path}]"; fi
    fi
    out+="${out:+; }${item:0:240}"
  done
  (( n <= HC_BRIEF_MAX )) || out+="; … $(( n - HC_BRIEF_MAX )) more"
  [[ -z "$out" ]] || printf '. Fatal: %s' "$out"
}

# "beaten 0, mismatch 0, latent 2 (accepted 1), warn 3, pending 1" from HC_SUMMARY.
hc_summary_text() {
  local f k
  local -A n=()
  local -a parts=()
  if [[ -z "$HC_SUMMARY" ]]; then
    echo "the check could not run (exit ${HC_RC:-?})"; return 0
  fi
  IFS='|' read -r -a parts <<< "$HC_SUMMARY"
  for f in "${parts[@]}"; do
    k="${f%%=*}"
    if [[ "$f" == *=* ]]; then n["$k"]="${f#*=}"; fi
  done
  printf 'beaten %s, mismatch %s, latent %s (accepted %s), warn %s' \
    "${n[beaten]:-?}" "${n[mismatch]:-?}" "${n[latent]:-?}" "${n[accepted]:-?}" "${n[warn]:-?}"
  if [[ "${n[pending]:-0}" != "0" ]]; then printf ', pending %s (checked again after the install)' "${n[pending]}"; fi
  if [[ "${HC_RC:-}" == "4" ]]; then printf '; %s NOT written' "$HOST_CHECK_STATE"; fi
  printf '\n'
}

# Phase 1, both roles, read-only. Stops HERE — before any mutation — on a FAIL row,
# unless PHASE1_ONLY=1 (reported, not fatal in inspection mode). A pristine file Phase
# 2 restores needs its effect proof: an OK row of family pristine for its path (a
# MISMATCH row there is already a FAIL); no row at all is a FAIL too.
host_invariants_phase1() {
  local row sev n_fail=0 v fam path pr dst
  local -a fatal=()
  local -A proven=()
  log "host invariants (scripts/vpn-bot-host-check --pre-install, role ${NODE_ROLE:-main}): the host as Phase 2 would leave it"
  host_invariants_run "$1" phase1
  if (( HC_RC >= 2 )); then
    phase1_stop host_check "" "host invariants: the check could not run (exit ${HC_RC}, see above) — nothing was changed"
    return 0
  fi
  for row in "${HC_ROWS[@]}"; do
    sev="$(hc_severity "$row")"
    IFS='|' read -r v fam _ path _ <<< "$row"
    if [[ "$fam" == pristine ]] && [[ "$v" == OK || "$v" == MISMATCH ]]; then proven["$path"]=1; fi
    case "$sev" in
      OK)   if [[ "$fam" == pristine ]]; then log "  $(hc_row_text OK "$row")"; fi ;;   # the effect proof
      FAIL) n_fail=$(( n_fail + 1 )); fatal+=("$row"); warn "  $(hc_row_text FAIL "$row")" ;;
      WARN) warn "  $(hc_row_text WARN "$row")" ;;
      *)    log "  $(hc_row_text INFO "$row")" ;;
    esac
  done
  while IFS= read -r pr; do
    [[ -n "$pr" ]] || continue
    dst="$(hc_logical "${pr%%|*}")"
    if [[ -z "${proven[$dst]+x}" ]]; then
      n_fail=$(( n_fail + 1 ))
      fatal+=("pristine|${dst}")
      warn "  FAIL pristine ${dst} — the host check gave no effect proof for restoring its package default"
      deploy_stop host_effect "$dst" "no proof that restoring the package default of ${dst} changes nothing"
    fi
  done < <(hc_pristine_restores)
  log "host invariants: $(hc_summary_text)"
  (( n_fail > 0 )) || return 0
  warn "host invariants: ${n_fail} FAIL finding(s) above — BEATEN, MISMATCH, LATENT on an sshd auth key, or a package default without its effect proof"
  warn "  a repo value that is not in effect is not deployed: fix the host (or the repo) and re-run;"
  warn "  a LATENT that is meant to stay goes into deploy/host/accepted-overrides.list (there is no knob)"
  for row in "${fatal[@]}"; do
    [[ "$row" != "pristine|"* ]] || continue   # its stop line is above
    host_invariant_stop "$row"
  done
  phase1_stop_end "host invariants" "host invariants: ${n_fail} fatal finding(s) — nothing was changed$(hc_fatal_brief "${fatal[@]}")"
}

# The stop line of one FAIL row, "VERDICT|family|key|path|text": the text names the family
# and the key, `file` is the file the row is about (a BEATEN: the file that wins).
host_invariant_stop() {
  local v fam key path text code
  IFS='|' read -r v fam key path text <<< "$1"
  case "$v" in
    BEATEN) code=host_beaten ;;
    LATENT) code=host_latent ;;
    *)      if [[ "$fam" == pristine ]]; then code=host_effect; else code=host_mismatch; fi ;;
  esac
  [[ "$path" != "-" ]] || path=""
  deploy_stop "$code" "$path" "${fam} ${key}: ${text}"
}

# Phase 2, both roles, after the host files (and the role's unit) are installed. A
# BEATEN or MISMATCH means the repo's host state is not in effect after this very
# deploy: rollback_now, the path the ssh gate takes. Writes HOST_CHECK_STATE.
host_invariants_phase2() {
  local row v
  local -a fatal=()
  log "host invariants after the install (scripts/vpn-bot-host-check, role ${NODE_ROLE:-main})"
  host_invariants_run "$1" phase2
  if (( HC_RC >= 2 && HC_RC != 4 )); then
    rollback_now "host invariants: the check could not run after the install (exit ${HC_RC})"
  fi
  for row in "${HC_ROWS[@]}"; do
    v="${row%%|*}"
    case "$v" in
      BEATEN|MISMATCH) fatal+=("$row"); warn "  $(hc_row_text FAIL "$row")" ;;
      LATENT|WARN)     warn "  $(hc_row_text WARN "$row")" ;;
      ACCEPTED|INFO|PENDING) log "  $(hc_row_text INFO "$row")" ;;
    esac
  done
  log "host invariants: $(hc_summary_text)"
  if (( HC_RC == 4 )); then warn "host invariants: ${HOST_CHECK_STATE} could not be written — the rows above are the verdict"; fi
  if (( ${#fatal[@]} > 0 )); then
    rollback_now "host invariants after the install: ${#fatal[@]} BEATEN/MISMATCH finding(s) (above) — the repo's host state is not in effect"
  fi
}

# The rows a report carries: every one but OK (an effect proof of class pristine
# excepted), with its severity for this phase.
host_invariants_report_rows() {
  local row sev
  for row in "${HC_ROWS[@]}"; do
    sev="$(hc_severity "$row")"
    if [[ "$sev" == OK && "$row" != OK\|pristine\|* ]]; then continue; fi
    printf '    %s\n' "$(hc_row_text "$sev" "$row")"
  done
}

# PHASE1_ONLY report section, both roles.
host_invariants_report_block() {
  printf '\n  --- Host invariants (scripts/vpn-bot-host-check, role %s — docs/host-state.md#effective-state) ---\n' "${NODE_ROLE:-main}"
  if [[ -z "$HC_RC" ]]; then printf '    not run\n'; return 0; fi
  printf '    %s\n' "$(hc_summary_text)"
  host_invariants_report_rows
  printf '    FAIL = a real deploy stops here; WARN = reported; PENDING = Phase 2 checks it after the install;\n'
  printf '    OK pristine = the proof that restoring a package default changes nothing effective\n'
}

# --------------------------------------------------------------------------- #
# bot.log scanning — the bot logs to a FILE ($LOG_DIR/bot.log), NOT journald, so
# a journal-only scan is always green (a false all-clear). We capture the file's
# byte size before starting the bot and read only the bytes appended afterwards.
# --------------------------------------------------------------------------- #
# The single error regex, shared by the live scan and the report's 7-day sample.
LOG_ERR_RE='(Traceback \(most recent call last\)|(^|[[:space:]])(ERROR|CRITICAL)([[:space:]]|:))'

# Byte size of a file, or 0 if it does not exist.
file_size() { [[ -f "$1" ]] && stat -c %s "$1" 2>/dev/null || echo 0; }

# Emit the text appended to bot.log after byte offset $1. If the live file is now
# SMALLER than the offset it was rotated between snapshot and scan: emit the tail
# of the rotated predecessor (bot.log.1 or bot.log.1.gz) from the offset onward,
# followed by the whole new bot.log — so no appended line is missed. No time
# filtering: bot.log stamps differ from DEPLOY_START and Traceback continuation
# lines carry no timestamp at all; only the byte offset is trustworthy.
collect_bot_log_tail() {
  local off="$1" cur
  [[ -f "$BOT_LOG" ]] || return 0
  cur="$(file_size "$BOT_LOG")"
  if (( cur >= off )); then
    tail -c +"$((off + 1))" "$BOT_LOG"
  else
    if   [[ -f "${BOT_LOG}.1" ]]; then
      tail -c +"$((off + 1))" "${BOT_LOG}.1"
    elif [[ -f "${BOT_LOG}.1.gz" ]] && command -v gzip >/dev/null 2>&1; then
      gzip -dc "${BOT_LOG}.1.gz" 2>/dev/null | tail -c +"$((off + 1))"
    fi
    cat "$BOT_LOG"
  fi
}

# Apply LOG_ERR_RE to stdin text, then drop allowlisted lines
# (deploy/log-scan-ignore.txt). Surviving lines are echoed (empty if clean).
scan_text_for_errors() {
  local text hits ignore root="${LOG_SCAN_ROOT:-$WT}"
  text="$(cat)"
  hits="$(printf '%s\n' "$text" | grep -E "$LOG_ERR_RE" || true)"
  if [[ -n "$hits" && -f "$root/deploy/log-scan-ignore.txt" ]]; then
    ignore="$(mktemp)"
    grep -vE '^[[:space:]]*(#|$)' "$root/deploy/log-scan-ignore.txt" > "$ignore" || true
    if [[ -s "$ignore" ]]; then hits="$(printf '%s\n' "$hits" | grep -vE -f "$ignore" || true)"; fi
    rm -f "$ignore"
  fi
  printf '%s' "$hits"
}

# Print up to $2 (default 3) LOG_ERR_RE matches from the text in $1, each line
# indented by six spaces — the "up to N examples" sample used by the report.
#
# SIGPIPE-SAFETY (why `awk 'NR<=n'`, never `grep ... | head -n N`):
#   Under `set -o pipefail` + `set -e`, a downstream `head -n N` closes the pipe
#   after N lines; the upstream `grep` then takes SIGPIPE and exits 141, pipefail
#   propagates 141, and errexit aborts the whole deploy. This only fires when the
#   scan finds MORE than N matches (a dirty log) — invisible on a clean one — so
#   it is exactly the crash you get in the incident you were scanning for. `awk
#   'NR<=n'` reads its input to EOF (it just stops PRINTING after n lines), so the
#   producer is never killed. Kept as a named function so the DEPLOY_SELFTEST seam
#   can drive it directly (it is defined before the seam's early return).
print_log_scan_examples() {
  local text="$1" limit="${2:-3}"
  printf '%s\n' "$text" | grep -E "$LOG_ERR_RE" | awk -v n="$limit" 'NR<=n' | sed 's/^/      /'
}

# Last active (non-comment) value of KEY= in a unit file; empty if absent.
unit_val() {
  local file="$1" key="$2" line
  [[ -f "$file" ]] || { printf ''; return 0; }
  line=$(grep -E "^[[:space:]]*${key}=" "$file" 2>/dev/null | grep -vE '^[[:space:]]*[#;]' | tail -n1 || true)
  line="${line#*=}"
  # Trim surrounding whitespace (same approach as env_val; avoids xargs de-quoting/splitting).
  line="$(printf '%s' "$line" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
  printf '%s' "$line"
}
# The downstream grep reads to EOF (no `-q`, output discarded) so a unit file with
# a duplicate KEY= cannot SIGPIPE the upstream grep and flip this to a false "no"
# under pipefail. Exit status is unchanged: 0 iff an active KEY= line exists.
unit_has() { grep -E "^[[:space:]]*${2}=" "$1" 2>/dev/null | grep -vE '^[[:space:]]*[#;]' >/dev/null; }

# Read a KEY from the (root-owned) .env file; last active wins, quotes stripped.
env_val() {
  local key="$1" line val
  [[ -f "$ENV_FILE" ]] || { printf ''; return 0; }
  line=$(grep -E "^[[:space:]]*${key}=" "$ENV_FILE" 2>/dev/null | grep -vE '^[[:space:]]*#' | tail -n1 || true)
  val="${line#*=}"
  val="$(printf '%s' "$val" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' \
                                  -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/")"
  printf '%s' "$val"
}
# The true values of config/settings.py _bool (case-insensitive, surrounding blanks
# ignored); scripts/vpn-bot-host-check gate_open is the same table
# (tests/test_bool_parity.py runs all three).
is_true() {
  local v="${1,,}"
  v="${v#"${v%%[![:space:]]*}"}"; v="${v%"${v##*[![:space:]]}"}"
  case "$v" in true|1|yes|y|on) return 0;; *) return 1;; esac
}

# PYTHONOPTIMIZE in .env reaches the bot, vpn-bot-subscription and hy2-auth (their
# units read .env), and they refuse to start under it: -O strips the asserts that check
# their invariants (utils/optimize_guard.py, audit Z12-035). Phase 1 refuses it here,
# before anything changes. Empty and "0" are CPython's "not optimized".
python_optimize_check() {
  local value
  value="$(env_val PYTHONOPTIMIZE)"
  [[ -z "$value" || "$value" =~ ^0+$ ]] && return 0
  phase1_stop env_optimize "$ENV_FILE" "${ENV_FILE} has PYTHONOPTIMIZE=${value}: the bot, vpn-bot-subscription and hy2-auth refuse to start under python -O / PYTHONOPTIMIZE (asserts check their invariants, utils/optimize_guard.py). Remove that line from ${ENV_FILE} and re-run; nothing was changed."
}

# The stricter .env reader for NODE_ROLE (and nothing on the main path): the sed
# pipeline of scripts/vpnbot-hy2-warp-mark (HYSTERIA2_PORT), which on top of
# env_val's quotes/whitespace/last-wins also takes an `export ` prefix, spaces
# around `=` and an inline `# comment`. scripts/vpn-relay-apply carries the SAME
# pipeline for the RELAY_* keys; tests/test_relay_deploy.py runs one fixture matrix
# through all three and requires identical results — change them together.
# env_val is deliberately NOT switched over: every main-role read would change.
env_sed_val() {
  local key="$1" file="${2:-$ENV_FILE}"
  [[ "$key" =~ ^[A-Z_][A-Z0-9_]*$ ]] || return 1
  [[ -r "$file" ]] || return 0
  sed -n "s/^[[:space:]]*\(export[[:space:]]\+\)\?${key}[[:space:]]*=[[:space:]]*//p" "$file" \
    | tail -n1 | sed -e 's/[[:space:]]*#.*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/" -e 's/[[:space:]]*$//'
}

# --------------------------------------------------------------------------- #
# Host role (see the HOST ROLE block in the header)
# --------------------------------------------------------------------------- #
# Sets NODE_ROLE to main | relay. Absent or empty = main (every host deployed
# before roles existed). Anything else is refused HERE, before the first mutation
# of either role — a typo must never fall through to "main" on a relay or the
# other way round.
resolve_node_role() {
  local raw
  raw="$(env_sed_val NODE_ROLE)"
  case "$raw" in
    ""|main) NODE_ROLE="main" ;;
    relay)   NODE_ROLE="relay" ;;
    *) STOP="node_role ${ENV_FILE}" die "NODE_ROLE='${raw}' in ${ENV_FILE} is not a known host role (main | relay) — refusing to deploy; nothing was changed" ;;
  esac
}

# Refuse a host whose running services contradict its declared role, before the
# first mutation. Two directions:
#   relay declared, but this is a bot server (vpn-bot or xray active): a relay
#     deploy would leave the bot unmanaged, and the bot's own deploy would be
#     skipped — the .env is almost certainly the wrong one.
#   main declared (or NODE_ROLE missing), but this is a relay (vpn-relay active, no
#     vpn-bot unit at all): the main deploy would fail half-way on the missing
#     prod venv/DB at best; the most likely cause is a relay .env that lost its
#     NODE_ROLE line.
role_guard() {
  local u
  case "$NODE_ROLE" in
    relay)
      for u in "$BOT_UNIT" "xray.service"; do
        if [[ "$(systemctl is-active "$u" 2>/dev/null || true)" == "active" ]]; then
          STOP="node_role ${ENV_FILE}" die "NODE_ROLE=relay in ${ENV_FILE}, but ${u} is active on this host — this looks like the main server. Refusing to deploy a relay over it; nothing was changed"
        fi
      done
      ;;
    main)
      if [[ "$(systemctl is-active "$RELAY_UNIT" 2>/dev/null || true)" == "active" ]] && ! unit_exists "$BOT_UNIT"; then
        STOP="node_role ${ENV_FILE}" die "${RELAY_UNIT} is active and ${BOT_UNIT} does not exist — this looks like a relay, but ${ENV_FILE} has no NODE_ROLE=relay (role resolved: main). Add NODE_ROLE=relay (deploy/relay/relay.env.example) and re-run; nothing was changed"
      fi
      ;;
  esac
}

# Read schema_meta.schema_version from the live DB. Prints the bare integer on a
# clean read, or NOTHING (empty) when the value cannot be read — a missing DB, a
# sqlite3 error, or a busy that outlasts the CLI timeout. The caller MUST treat
# empty as "unknown", never as the number 0: coercing an unreadable read to 0 (the
# old behaviour) makes a healthy deploy indistinguishable from a schema that
# regressed to 0, which is how a transient SQLITE_BUSY faked a rollback. `-cmd
# '.timeout N'` makes the CLI wait out a momentary SQLITE_BUSY (the default CLI
# busy_timeout is 0) — the same contention the bot rides out with its own 5000ms
# timeout while it applies migrations at startup — so a passing lock is not a miss.
# Always returns 0 so `VAR=$(schema_version)` is safe under `set -e`.
schema_version() {
  local v
  v=$(sqlite3 -cmd ".timeout ${SQLITE_BUSY_TIMEOUT_MS}" "$DB_PATH" \
        "SELECT value FROM schema_meta WHERE key='schema_version';" 2>/dev/null || true)
  if [[ "$v" =~ ^[0-9]+$ ]]; then printf '%s' "$v"; fi
  return 0
}

# The schema version the DEPLOYED code targets, read from the just-checked-out
# db/database.py (`CURRENT_SCHEMA_VERSION = N`). MUST be called AFTER Phase 2's
# `git checkout -f -B main <DEPLOY_SHA>` so it reflects the incoming SHA, not the
# outgoing tree. The assignment is anchored to the start of line
# (^CURRENT_SCHEMA_VERSION) and must match EXACTLY once: zero matches (constant renamed/moved) or more than one
# (ambiguous) is a hard fail, never a silent default — a wrong target would turn
# the gate back into theatre. Sets SCHEMA_EXPECT; die()s (does NOT roll back) on
# any ambiguity, so it never fabricates a value.
resolve_expected_schema() {
  local file="db/database.py" n line
  [[ -f "$file" ]] || die "cannot resolve expected schema: ${file} missing from the checkout"
  n="$(grep -cE '^CURRENT_SCHEMA_VERSION[[:space:]]*=[[:space:]]*[0-9]+' "$file" || true)"
  [[ "$n" == "1" ]] || die "expected schema: need exactly one ^CURRENT_SCHEMA_VERSION assignment in ${file}, found ${n} — refusing to guess"
  line="$(grep -E '^CURRENT_SCHEMA_VERSION[[:space:]]*=[[:space:]]*[0-9]+' "$file")"
  SCHEMA_EXPECT="$(printf '%s' "$line" | sed -E 's/^CURRENT_SCHEMA_VERSION[[:space:]]*=[[:space:]]*([0-9]+).*$/\1/')"
}

# Last $1 (default CRASH_JOURNAL_LINES) journal entries for the bot unit,
# restricted to this deploy when DEPLOY_START is set. Always succeeds: a host
# without journalctl, or an empty journal, prints nothing instead of aborting
# under `set -e`.
#
# THE CAP IS journalctl's OWN `-n`, never a `$(...)` + `tail` trim afterwards.
# `-n N` makes journald seek to the END of the unit's journal and walk backwards
# N entries — constant work whatever the journal weighs. Reading the whole thing
# and trimming later is O(journal): on a host whose journal carries days of
# every-few-seconds observer chatter that is minutes of one core at 100%, and
# this is the CRASH path — it runs precisely when the bot is already down and the
# operator is waiting for the traceback, so it may never be slow. (Cost was real,
# not theoretical: the unbounded read wedged a 60s-timeout test on the 1-CPU
# production host and blocked the whole deploy.) `--since` is kept on top of `-n`
# so a crash dump cannot show pre-deploy lines as if they were this deploy's.
#
# `-n` counts ENTRIES, not lines, so a multi-line traceback logged as one entry
# arrives whole rather than beheaded by a line-count trim — strictly better than
# the `tail -n` this replaced. There is no pipeline left here, hence no SIGPIPE
# hazard to reason about (see print_log_scan_examples for why that mattered).
bot_journal_tail() {
  local lines="${1:-$CRASH_JOURNAL_LINES}"
  command -v journalctl >/dev/null 2>&1 || return 0
  # CRASH_JOURNAL_LINES is an env knob: a non-numeric value would make journalctl
  # reject `-n` and, with stderr silenced, silently print nothing at all — the one
  # moment the dump matters. Fall back to the documented default instead.
  [[ "$lines" =~ ^[1-9][0-9]*$ ]] || lines=40
  if [[ -n "$DEPLOY_START" ]]; then
    journalctl -u "$BOT_UNIT" -n "$lines" --since "$DEPLOY_START" --no-pager -o cat 2>/dev/null || true
  else
    journalctl -u "$BOT_UNIT" -n "$lines" --no-pager -o cat 2>/dev/null || true
  fi
}

# Crash-loop detector, polled DURING the schema wait. Prints a human-readable
# reason and returns 0 when the bot is no longer running healthily; returns 1 and
# prints nothing otherwise. $1 = the NRestarts value observed when the wait began.
#
# Why NRestarts has to be watched over time rather than read once: the old gate
# sampled it a single time right after `is-active` went true — about 7s into the
# start, BEFORE the first crash. A bot that dies in bootstrap() and is restarted by
# `Restart=on-failure` therefore always passed that check with NRestarts=0, and the
# deploy went on to spend the whole SCHEMA_WAIT_TIMEOUT window waiting for a schema
# bump that a crash-looping process was never going to make — then blamed the
# migration ("schema migration did not reach 33") instead of the crash that caused
# it. Comparing against the baseline (not against 0) also keeps this correct if the
# unit had restarts on its counter before the wait started.
bot_crash_loop_reason() {
  local baseline="$1" now state
  now="$(systemctl show -p NRestarts --value "$BOT_UNIT" 2>/dev/null || true)"
  state="$(systemctl is-active "$BOT_UNIT" 2>/dev/null || true)"
  if [[ "$now" =~ ^[0-9]+$ && "$baseline" =~ ^[0-9]+$ ]] && (( now > baseline )); then
    printf 'vpn-bot restarted %s time(s) during the schema wait (NRestarts=%s, was %s; is-active=%s)' \
      "$(( now - baseline ))" "$now" "$baseline" "${state:-unknown}"
    return 0
  fi
  # A unit that exhausted its start-limit stops flapping and sits in `failed`, so
  # NRestarts can stop growing while the bot is definitively down.
  if [[ "$state" == "failed" ]]; then
    printf 'vpn-bot is in failed state during the schema wait (NRestarts=%s)' "${now:-unknown}"
    return 0
  fi
  return 1
}

# Wait for the live schema to reach the deployed code's target ($1 = expected),
# then gate on the ACTUAL observed value. Polls schema_version() every 2s (a
# transient SQLITE_BUSY is already ridden out inside schema_version by the CLI
# .timeout, so a poll yields a real number or a real "unknown") until the schema
# reaches the target or SCHEMA_WAIT_TIMEOUT elapses. Sets SCHEMA_AFTER (global,
# for the report). Decision after the wait:
#   after == expected             -> OK
#   after  < expected (timed out) -> rollback_now (migration stuck / regressed)
#   after  > expected             -> rollback_now, unless ALLOW_SCHEMA_DOWNGRADE=1
#   after unreadable              -> die (hard fail; never a fabricated-zero rollback)
#
# Every poll also asks bot_crash_loop_reason whether the bot is still alive. A
# crash-looping bot short-circuits the wait immediately and rolls back with the
# journal tail attached, so the operator gets the real traceback in ~15s instead of
# a full timeout followed by a diagnosis that points at the wrong thing.
verify_schema_migration() {
  local expected="$1" deadline reason restarts_before
  SCHEMA_AFTER=""
  restarts_before="$(systemctl show -p NRestarts --value "$BOT_UNIT" 2>/dev/null || true)"
  deadline=$(( SECONDS + SCHEMA_WAIT_TIMEOUT ))
  log "waiting up to ${SCHEMA_WAIT_TIMEOUT}s for schema to reach ${expected} (polling schema_version every 2s; NRestarts=${restarts_before:-unknown} at start)"
  while :; do
    SCHEMA_AFTER="$(schema_version)"
    if [[ "$SCHEMA_AFTER" =~ ^[0-9]+$ ]] && (( SCHEMA_AFTER >= expected )); then break; fi
    if reason="$(bot_crash_loop_reason "$restarts_before")"; then
      warn "${reason}; aborting the ${SCHEMA_WAIT_TIMEOUT}s schema wait early — last ${CRASH_JOURNAL_LINES} journal lines of ${BOT_UNIT} follow"
      bot_journal_tail "$CRASH_JOURNAL_LINES" >&2
      rollback_now "${reason} — the bot never reached schema ${expected} (live schema ${SCHEMA_AFTER:-unknown}) because it is not staying up; see the journal tail above for the real error"
    fi
    (( SECONDS < deadline )) || break
    sleep 2
  done

  if ! [[ "$SCHEMA_AFTER" =~ ^[0-9]+$ ]]; then
    die "schema_version unreadable after ${SCHEMA_WAIT_TIMEOUT}s (sqlite3/DB error, empty read) — refusing to treat an unreadable schema as a regression"
  fi
  if (( SCHEMA_AFTER < expected )); then
    rollback_now "schema migration did not reach ${expected} within ${SCHEMA_WAIT_TIMEOUT}s (stuck at ${SCHEMA_AFTER})"
  elif (( SCHEMA_AFTER > expected )); then
    if [[ "$ALLOW_SCHEMA_DOWNGRADE" == "1" ]]; then
      warn "live schema ${SCHEMA_AFTER} is newer than the deployed code target ${expected}; ALLOW_SCHEMA_DOWNGRADE=1 set — proceeding with the downgrade"
    else
      rollback_now "live schema ${SCHEMA_AFTER} is newer than the deployed code target ${expected} (regression or foreign schema); set ALLOW_SCHEMA_DOWNGRADE=1 to allow a deliberate downgrade"
    fi
  fi
  log "schema_version(after)=${SCHEMA_AFTER} (target ${expected})"
}

rotate_backups() {
  local f
  # `|| true`: on a fresh host the glob matches nothing and `ls` exits non-zero;
  # with `set -o pipefail` + `set -e` that would otherwise abort the whole deploy.
  # shellcheck disable=SC2012  # our own backup-<tag>-<ts>.tar.gz names; ls -t is the sort
  ls -1t "$BACKUP_DIR"/backup-*.tar.gz 2>/dev/null | tail -n +"$((BACKUP_KEEP + 1))" | while IFS= read -r f; do
    rm -f "$f" "$(backup_meta_path "$f")"
  done || true
  # A .meta whose archive is gone (removed by hand, or by a rotation before .meta existed).
  for f in "$BACKUP_DIR"/backup-*.meta; do
    [[ -f "$f" && ! -e "${f%.meta}.tar.gz" ]] && rm -f "$f"
  done
  return 0
}

# --------------------------------------------------------------------------- #
# What a deploy backup holds — its .meta (docs/version-rollback.md)
# --------------------------------------------------------------------------- #
# The archive's name carries the commit being DEPLOYED when it was taken (TAG), not the
# version it holds: that is PREV_SHA, the tree before the deploy. So each backup gets a
# sidecar `backup-<tag>-<ts>.meta` (0600, next to it, rotated with it):
#   version=1  kind=deploy|rollback  prev_sha=<40 hex>  schema=<schema_version of the DB
#   snapshot>  target=<tag>  created=<UTC ISO-8601>
# An archive from before the .meta: the version is HEAD in the reflog just BEFORE the
# archive's time (the backup is taken right before the tree moves), the schema is read
# from the DB snapshot inside the archive. Best effort: a backup without a .meta is still
# a backup for rollback(); only the version rollback needs to know what it holds.
backup_meta_path() { printf '%s.meta' "${1%.tar.gz}"; }

backup_meta_write() {   # <archive> <prev_sha> <schema> <kind> <target>
  local meta tmp
  meta="$(backup_meta_path "$1")"
  tmp="${meta}.tmp.$$"
  {
    printf 'version=1\nkind=%s\nprev_sha=%s\nschema=%s\ntarget=%s\ncreated=%s\n' \
      "$4" "$2" "$3" "$5" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  } > "$tmp" && chmod 0600 "$tmp" && mv -f "$tmp" "$meta" && return 0
  rm -f "$tmp"
  warn "could not write ${meta} — the backup is fine for a rollback, the version rollback will read its version from the reflog"
  return 0
}

# Value of KEY in a .meta file (empty when absent).
backup_meta_val() {
  local file="$1" key="$2"
  [[ -f "$file" ]] || return 0
  sed -n "s/^${key}=//p" "$file" | tail -n1
}

# The archive's time from its name (backup-<tag>-YYYYmmddTHHMMSS[.tar.gz], the host's
# local time as deploy.sh wrote it), as epoch seconds; empty when the name has none.
backup_name_epoch() {
  local base ts
  base="${1##*/}"; base="${base%.tar.gz}"
  ts="${base##*-}"
  [[ "$ts" =~ ^([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})$ ]] || return 0
  date -d "${BASH_REMATCH[1]}-${BASH_REMATCH[2]}-${BASH_REMATCH[3]} ${BASH_REMATCH[4]}:${BASH_REMATCH[5]}:${BASH_REMATCH[6]}" +%s 2>/dev/null || true
}

# HEAD in the checkout's reflog just before epoch $1: the newest entry STRICTLY older
# (the deploy's own checkout lands in the archive's second or later). Empty when the
# reflog does not reach back that far — never the oldest entry instead.
reflog_head_before() {
  local when="$1" sha stamp
  [[ "$when" =~ ^[0-9]+$ ]] || return 0
  while read -r sha stamp; do
    stamp="${stamp#HEAD@\{}"; stamp="${stamp%\}}"
    [[ "$stamp" =~ ^[0-9]+$ ]] || continue
    if (( stamp < when )); then printf '%s' "$sha"; return 0; fi
  done < <(git log -g --format='%H %gd' --date=unix HEAD 2>/dev/null || true)
  return 0
}

# The schema_version of the DB snapshot inside archive $1 (empty when unreadable).
archive_db_schema() {
  local archive="$1" tmp member v=""
  member="./${DB_PATH#/}"
  tmp="$(mktemp -d)" || return 0
  if tar -xzf "$archive" -C "$tmp" "$member" >/dev/null 2>&1 && [[ -f "${tmp}/${DB_PATH#/}" ]]; then
    v="$(sqlite3 -readonly "${tmp}/${DB_PATH#/}" "SELECT value FROM schema_meta WHERE key='schema_version';" 2>/dev/null || true)"
  fi
  rm -rf "$tmp"
  [[ "$v" =~ ^[0-9]+$ ]] && printf '%s' "$v"
  return 0
}

# The CURRENT_SCHEMA_VERSION of revision $1 (empty when it does not say exactly once).
revision_schema() {
  local text n
  text="$(git show "${1}:db/database.py" 2>/dev/null || true)"
  n="$(printf '%s\n' "$text" | grep -cE '^CURRENT_SCHEMA_VERSION[[:space:]]*=[[:space:]]*[0-9]+' || true)"
  [[ "$n" == "1" ]] || return 0
  printf '%s\n' "$text" | sed -nE 's/^CURRENT_SCHEMA_VERSION[[:space:]]*=[[:space:]]*([0-9]+).*$/\1/p'
}

# What deploy backup $1 holds: BK_SHA (40 hex or ""), BK_SCHEMA (its DB's), BK_CREATED
# (UTC ISO-8601), BK_SOURCE (meta | reflog | none).
backup_facts() {
  local archive="$1" meta epoch
  BK_SHA=""; BK_SCHEMA=""; BK_CREATED=""; BK_SOURCE="none"
  meta="$(backup_meta_path "$archive")"
  epoch="$(backup_name_epoch "$archive")"
  [[ -z "$epoch" ]] || BK_CREATED="$(date -u -d "@${epoch}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || true)"
  if [[ -f "$meta" ]]; then
    BK_SHA="$(backup_meta_val "$meta" prev_sha)"
    BK_SCHEMA="$(backup_meta_val "$meta" schema)"
    BK_CREATED="$(backup_meta_val "$meta" created)"
    BK_SOURCE="meta"
  elif [[ -n "$epoch" ]]; then
    BK_SHA="$(reflog_head_before "$epoch")"
    [[ -z "$BK_SHA" ]] || BK_SOURCE="reflog"
  fi
  [[ "$BK_SHA" =~ ^[0-9a-f]{40}$ ]] || { BK_SHA=""; BK_SOURCE="none"; }
  [[ "$BK_SCHEMA" =~ ^[0-9]+$ ]] || BK_SCHEMA="$(archive_db_schema "$archive")"
  return 0
}

# May the version rollback take a backup whose facts backup_facts set, with the live
# schema $1? Sets RB_VERDICT (yes|no), RB_DB (keep|restore|-), RB_REASON (a code),
# RB_CODE_SCHEMA. Read-only. The rules (docs/version-rollback.md):
#   the revision must be known, a commit here, strictly BEHIND HEAD (a rollback goes
#   back; forward is «Обновить бота»); its code schema equal to the live one keeps the
#   live DB; a lower one restores the DB of the archive, which must be at exactly that
#   schema; a higher one, or an unknown one, is refused.
rollback_verdict() {
  local live="$1" head
  RB_VERDICT="no"; RB_DB="-"; RB_REASON=""; RB_CODE_SCHEMA=""
  if [[ -z "$BK_SHA" ]]; then RB_REASON="unknown_version"; return 0; fi
  if ! git cat-file -e "${BK_SHA}^{commit}" 2>/dev/null; then RB_REASON="missing_commit"; return 0; fi
  head="$(git rev-parse HEAD 2>/dev/null || true)"
  if [[ "$BK_SHA" == "$head" ]]; then RB_REASON="current"; return 0; fi
  if ! git merge-base --is-ancestor "$BK_SHA" "$head" 2>/dev/null; then RB_REASON="not_older"; return 0; fi
  RB_CODE_SCHEMA="$(revision_schema "$BK_SHA")"
  if [[ -z "$RB_CODE_SCHEMA" || ! "$live" =~ ^[0-9]+$ ]]; then RB_REASON="schema_unknown"; return 0; fi
  if (( RB_CODE_SCHEMA > live )); then RB_REASON="schema_newer"; return 0; fi
  if (( RB_CODE_SCHEMA == live )); then RB_VERDICT="yes"; RB_DB="keep"; RB_REASON="ok"; return 0; fi
  if [[ "$BK_SCHEMA" != "$RB_CODE_SCHEMA" ]]; then RB_REASON="schema_mismatch"; return 0; fi
  RB_VERDICT="yes"; RB_DB="restore"; RB_REASON="ok"
  return 0
}

# The main server's deploy backups, newest first (relay archives are not this role's).
deploy_backups() {
  # shellcheck disable=SC2012,SC2010  # our own backup-<tag>-<ts> names; ls -t is the sort
  ls -1t "$BACKUP_DIR"/backup-*.tar.gz 2>/dev/null | grep -v '/backup-relay-' || true
}

# ROLLBACK_LIST=1: one machine line per deploy backup (read by the wizard's rollback
# helper), every value one word:
#   [rollback:backup name=<file> created=<iso> sha=<40 hex|-> source=meta|reflog|none
#    db_schema=<n|-> code_schema=<n|-> live_schema=<n|-> eligible=yes|no db=keep|restore|-
#    reason=<code> bytes=<n>]
# then [rollback:head sha=<HEAD> live_schema=<n|->]. Read-only, no lock.
rollback_list() {
  local live head f
  live="$(schema_version)"
  head="$(git rev-parse HEAD 2>/dev/null || true)"
  printf '[rollback:head sha=%s live_schema=%s]\n' "${head:--}" "${live:--}"
  while IFS= read -r f; do
    [[ -n "$f" && -f "$f" && ! -L "$f" ]] || continue
    backup_facts "$f"
    rollback_verdict "$live"
    printf '[rollback:backup name=%s created=%s sha=%s source=%s db_schema=%s code_schema=%s live_schema=%s eligible=%s db=%s reason=%s bytes=%s]\n' \
      "${f##*/}" "${BK_CREATED:--}" "${BK_SHA:--}" "$BK_SOURCE" "${BK_SCHEMA:--}" "${RB_CODE_SCHEMA:--}" \
      "${live:--}" "$RB_VERDICT" "$RB_DB" "$RB_REASON" "$(file_size "$f")"
  done < <(deploy_backups)
  return 0
}

# --------------------------------------------------------------------------- #
# SSL / certifi probe of the prod venv (the PR #269 incident)
# --------------------------------------------------------------------------- #
# aiogram's AiohttpSession builds its TLS context exactly like this on the first
# request: ssl.create_default_context(cafile=certifi.where()). After the PR #269
# deploy the new bot died on its first start with FileNotFoundError on
# certifi/cacert.pem, systemd restarted it in a loop and the deploy rolled back.
# `pip check` cannot see such a fault: it checks the distributions' metadata, not
# whether the data file certifi names is on disk.
#
# WHERE it runs follows from Phase 2's order, not from a choice: the prod deps are
# installed INTO the live venv, and that happens after `systemctl stop vpn-bot`, the
# backup, the tree advance and the venv snapshot. So the probe on the NEW deps runs
# right after `pip check`, before anything else is installed and before the bot is
# started; by then the venv is already replaced, and a failure leaves through
# rollback_now — the existing path that puts .venv back from .venv.prev, the tree on
# PREV_SHA and starts the old bot. Nothing earlier can test the new deps: Phase 1
# installs nothing into the prod venv. Phase 1 probes the LIVE venv (current deps)
# instead, for the report; that result is never a gate — a deploy may be the fix.
#
# `-B`: no .pyc is written, so the Phase 1 probe stays read-only.
SSL_PROBE_PY='import ssl, certifi; ssl.create_default_context(cafile=certifi.where()); print(certifi.where())'
SSL_PROBE_PRE=""     # Phase 1: the live venv's result, one line (report)
SSL_PROBE_POST=""    # Phase 2: the new deps' result, one line (DEPLOY OK)

# One line about <venv>: "OK — <cafile>" or "FAILED — <last line of the error>".
# Returns 0 iff the context was built. Never fatal by itself.
venv_ssl_probe() {
  local py="${1%/}/bin/python" out rc
  if [[ ! -x "$py" ]]; then
    printf 'FAILED — %s is missing or not executable' "$py"; return 1
  fi
  out="$("$py" -B -c "$SSL_PROBE_PY" 2>&1)" && rc=0 || rc=$?
  if (( rc == 0 )); then
    printf 'OK — %s' "$(printf '%s\n' "$out" | tail -n 1)"; return 0
  fi
  printf 'FAILED (exit %s) — %s' "$rc" "$(printf '%s\n' "$out" | awk 'NF' | tail -n 1)"
  return 1
}

# Phase 2, right after the prod deps went into the live venv and `pip check` passed:
# the new venv must build the TLS context the bot builds on its first request. The
# venv is already replaced here (see the block above), so a failure is rollback_now.
assert_venv_ssl() {
  local rc
  log "probing the new prod venv: ssl.create_default_context(cafile=certifi.where())"
  SSL_PROBE_POST="$(venv_ssl_probe "$VENV")" && rc=0 || rc=$?
  if (( rc != 0 )); then
    rollback_now "the prod venv cannot build the TLS context aiogram builds on its first request (ssl.create_default_context(cafile=certifi.where())): ${SSL_PROBE_POST}. The new bot would die on start and loop (the PR #269 incident), so it is not started on these deps. Rolling back — the venv comes back from ${VENV_PREV}"
    # shellcheck disable=SC2317  # reached when a test replaces rollback_now
    return 1
  fi
  log "  ssl/certifi: ${SSL_PROBE_POST}"
}

# --------------------------------------------------------------------------- #
# Hardening non-regression (compare VALUES, not just presence)
# --------------------------------------------------------------------------- #
ps_rank()   { case "${1,,}" in strict) echo 3;; full) echo 2;; yes|true) echo 1;; *) echo 0;; esac; }
# yes/tmpfs make $HOME empty+inaccessible (strongest); read-only only blocks writes.
ph_rank()   { case "${1,,}" in yes|true|tmpfs) echo 2;; read-only) echo 1;; *) echo 0;; esac; }
bool_rank() { case "${1,,}" in yes|true|1|on) echo 1;; *) echo 0;; esac; }

check_hardening_regression() {
  local old="$1" new="$2" k ov nv
  for k in NoNewPrivileges PrivateTmp; do
    ov=$(bool_rank "$(unit_val "$old" "$k")"); nv=$(bool_rank "$(unit_val "$new" "$k")")
    (( nv < ov )) && phase1_stop unit_hardening deploy/vpn-bot.service "hardening regression: $k lowered ($(unit_val "$old" "$k" || true) -> $(unit_val "$new" "$k" || true))"
  done
  ov=$(ps_rank "$(unit_val "$old" ProtectSystem)"); nv=$(ps_rank "$(unit_val "$new" ProtectSystem)")
  (( nv < ov )) && phase1_stop unit_hardening deploy/vpn-bot.service "hardening regression: ProtectSystem lowered ($(unit_val "$old" ProtectSystem) -> $(unit_val "$new" ProtectSystem))"
  local new_ps_rank="$nv"
  ov=$(ph_rank "$(unit_val "$old" ProtectHome)"); nv=$(ph_rank "$(unit_val "$new" ProtectHome)")
  (( nv < ov )) && phase1_stop unit_hardening deploy/vpn-bot.service "hardening regression: ProtectHome lowered ($(unit_val "$old" ProtectHome) -> $(unit_val "$new" ProtectHome))"
  if unit_has "$old" ReadWritePaths && (( new_ps_rank == 3 )) && ! unit_has "$new" ReadWritePaths; then
    phase1_stop unit_hardening deploy/vpn-bot.service "hardening regression: ReadWritePaths removed while ProtectSystem=strict"
  fi
  return 0
}

# --------------------------------------------------------------------------- #
# Sudoers audit across the WHOLE /etc/sudoers.d/ directory, not just $SUDOERS_FILE.
# A generic shell/interpreter grant in ANY active file is fatal. A NOPASSWD: ALL
# grant is fatal when it can reach one of the project's service users
# (SUDOERS_SERVICE_USERS: the bot's, Hysteria2's, MTProxy's) — by name, by one of
# their groups, through ALL or through a User_Alias — and a WARNING for anyone else
# (an operator's own admin account is the operator's call, Z08-021). sudo ignores filenames containing a '.' or ending in '~', so
# such a file is inert TODAY but one rename from live — flag it (WARN), don't
# ignore it. (The host carries vpnbot.bak-pr118 exactly like this.)
SUDOERS_D="/etc/sudoers.d"
SUDOERS_SERVICE_USERS=(vpn-bot hysteria mtproxy)

# The NOPASSWD: ALL lines of sudoers text $1 whose user list can reach a project
# service user, one per line ("<user spec>: <line>"); nothing when none can.
sudoers_service_grants() {
  local users
  users="$(printf '%s ' "${SUDOERS_SERVICE_USERS[@]}" "${INCOMING_USER:-}")"
  printf '%s\n' "$1" | awk -v users="$users" '
    function reaches(spec,   n, i, item, a, m, j) {
      n = split(spec, a, ",")
      for (i = 1; i <= n; i++) {
        item = a[i]; gsub(/^[[:space:]!]+|[[:space:]]+$/, "", item)
        if (item == "ALL") return 1
        if (item ~ /^%/) { sub(/^%:?/, "", item); if (item in svc) return 1; continue }
        if (item in svc) return 1
        if (item ~ /^[A-Z][A-Z0-9_]*$/) {
          # A User_Alias: its members, or (not defined here) assume it may reach one.
          if (!(item in alias)) return 1
          if (reaches(alias[item])) return 1
        }
      }
      return 0
    }
    BEGIN { m = split(users, u, " "); for (j = 1; j <= m; j++) if (u[j] != "" && u[j] != "root") svc[u[j]] = 1 }
    /^[[:space:]]*(#|;|$)/ { next }
    { lines[++nl] = $0 }
    $1 == "User_Alias" {
      s = $0; sub(/^[[:space:]]*User_Alias[[:space:]]+/, "", s)
      name = s; sub(/[[:space:]]*=.*/, "", name); val = s; sub(/^[^=]*=[[:space:]]*/, "", val)
      # "User_Alias A = x : B = y" defines two: the first one keeps only its own members.
      sub(/[[:space:]]*:.*/, "", val)
      alias[name] = val
    }
    END {
      for (k = 1; k <= nl; k++) {
        if (lines[k] !~ /NOPASSWD:[[:space:]]*ALL/) continue
        # "alice, bob ALL=..." is one user list: join the commas before taking it.
        l = lines[k]; gsub(/[[:space:]]*,[[:space:]]*/, ",", l)
        split(l, f, /[[:space:]]+/); spec = (f[1] == "" ? f[2] : f[1])
        if (spec ~ /^(Defaults|User_Alias|Runas_Alias|Host_Alias|Cmnd_Alias)/) continue
        if (reaches(spec)) print spec ": " lines[k]
      }
    }'
}

check_sudoers_dir() {
  shopt -s nullglob
  local f base inert active hits
  local shell_re='/(sh|bash|dash|zsh|su|env|python[0-9.]*|perl|ruby|tee|find|vi|vim|less|more|awk|nmap|man)([[:space:]]|,|$)'
  for f in "${SUDOERS_D}"/*; do
    [[ -f "$f" ]] || continue
    base="$(basename "$f")"
    inert="no"
    if [[ "$base" == *.* || "$base" == *"~" ]]; then inert="yes"; fi
    log "validating sudoers file ${f} (inert=${inert})"
    if ! visudo -cf "$f" >/dev/null 2>&1; then
      if [[ "$inert" == "no" ]]; then phase1_stop sudoers "$f" "${f} fails visudo -c"
      else warn "${f} fails visudo -c (inert: sudo ignores this name)"; fi
    fi
    active="$(grep -vE '^[[:space:]]*[#;]' "$f" 2>/dev/null || true)"
    # grep reads to EOF (no `-q`, output discarded): a match on an early line of a
    # multi-line $active must not SIGPIPE the printf and hide the grant under pipefail.
    if printf '%s\n' "$active" | grep -E 'NOPASSWD:[[:space:]]*ALL' >/dev/null; then
      hits="$(sudoers_service_grants "$active")"
      if [[ "$inert" == "yes" ]]; then
        warn "${f} contains a NOPASSWD: ALL grant (currently inert)"
      elif [[ -n "$hits" ]]; then
        printf '%s\n' "$hits" | sed 's/^/    /' >&2
        phase1_stop sudoers "$f" "${f} gives a project service user (${SUDOERS_SERVICE_USERS[*]}) NOPASSWD: ALL (above) — remove that grant"
      else
        warn "${f} contains a NOPASSWD: ALL grant for an account that is not a service user of the project — the operator's decision, not fatal (Z08-021)"
      fi
    fi
    if printf '%s\n' "$active" | grep -E "$shell_re" >/dev/null; then
      if [[ "$inert" == "no" ]]; then phase1_stop sudoers "$f" "${f} grants a generic shell / interpreter command"
      else warn "${f} grants a generic shell / interpreter command (currently inert)"; fi
    fi
    if [[ "$inert" == "yes" ]]; then
      warn "backup/inert file in active sudoers dir: ${f} — sudo ignores names with a '.' (or trailing '~'), but one rename activates it; move it OUT of /etc/sudoers.d/"
    fi
  done
  shopt -u nullglob
}

# --------------------------------------------------------------------------- #
# WARP data-plane fact check (used after an AWG restart during rollback)
# --------------------------------------------------------------------------- #
# The AWG client subnet the check looks for: AWG_NETWORK of .env as `ip rule` prints
# it (the network address: 10.8.0.1/24 -> 10.8.0.0/24), the settings default when it is
# unset. A value that is not an IPv4 network leaves the default (the bot refuses such a
# .env anyway). An explicit WARP_SRCS from the caller wins.
resolve_warp_srcs() {
  local raw net
  [[ -z "$WARP_SRCS_OVERRIDE" ]] || return 0
  raw="$(env_val AWG_NETWORK)"
  net="$WARP_CLIENT_SUBNET_DEFAULT"
  if [[ -n "$raw" ]]; then
    net="$(python3 -I -c 'import ipaddress, sys
n = ipaddress.ip_network(sys.argv[1], strict=False)
print(n if n.version == 4 else "")' "$raw" 2>/dev/null || true)"
    [[ -n "$net" ]] || { warn "AWG_NETWORK=${raw} is not an IPv4 network — the WARP check looks for ${WARP_CLIENT_SUBNET_DEFAULT}"; net="$WARP_CLIENT_SUBNET_DEFAULT"; }
  fi
  WARP_SRCS=("$net" "$WARP_PROXY_SRC_DEFAULT")
}

warp_dataplane_ok() {
  local fwmark tbl src rules missing=()
  rules="$(ip rule show 2>/dev/null || true)"
  for src in "${WARP_SRCS[@]}"; do
    # grep reads to EOF (no `-q`, output discarded): an early hit in a many-line
    # `ip rule` dump must not SIGPIPE the printf and mark a present rule "missing"
    # under pipefail — this runs on the rollback path where a false miss is costly.
    printf '%s\n' "$rules" | grep -F "from ${src}" >/dev/null || missing+=("$src")
  done
  if (( ${#missing[@]} > 0 )); then
    echo "ip rule 'from <src>' absent for: ${missing[*]}"; return 1
  fi
  fwmark=$(awg show "$WARP_IFACE" fwmark 2>/dev/null || true)
  if [[ -z "$fwmark" || "$fwmark" == "off" || ! "$fwmark" =~ ^(0x[0-9a-fA-F]+|[0-9]+)$ ]]; then
    echo "WARP routing table undetermined (fwmark='${fwmark:-}') — NOT verified"; return 1
  fi
  tbl=$(( fwmark ))   # hex (0x..) or decimal -> decimal table id (never hardcode 51820)
  if [[ -z "$(ip route show table "$tbl" 2>/dev/null)" ]]; then
    echo "WARP route table $tbl is empty"; return 1
  fi
  echo "ip rule for [${WARP_SRCS[*]}] + route table $tbl present"; return 0
}

# --------------------------------------------------------------------------- #
# systemd-networkd foreign-rule guard (informational Phase 1 check)
# --------------------------------------------------------------------------- #
# Reports whether the drop-in that stops systemd-networkd from flushing WARP's
# `ip rule`s is BOTH present on disk AND active in the effective networkd config.
# "Active" is read from `systemd-analyze cat-config systemd/networkd.conf`, which
# renders the merged result of networkd.conf + every drop-in — so a shadowed or
# mis-ordered drop-in is caught, not just a missing file. Never fatal: WARP is
# modular and a host without networkd (or without WARP) legitimately lacks this.
# Echoes one status phrase and returns 0 (present+active) / 1 (otherwise).
networkd_foreign_rules_ok() {
  local merged file_state="absent" active="no"
  [[ -f "$NETWORKD_DROPIN_DST" ]] && file_state="present"
  if command -v systemd-analyze >/dev/null 2>&1; then
    # grep reads to EOF (output discarded): an early match must not SIGPIPE
    # systemd-analyze under pipefail and mis-report an active setting as absent.
    merged="$(systemd-analyze cat-config systemd/networkd.conf 2>/dev/null || true)"
    if printf '%s\n' "$merged" | grep -iE '^[[:space:]]*ManageForeignRoutingPolicyRules[[:space:]]*=[[:space:]]*no' >/dev/null; then
      active="yes"
    fi
  else
    echo "drop-in ${file_state}; effective state UNKNOWN (systemd-analyze not found)"; return 1
  fi
  if [[ "$file_state" == "present" && "$active" == "yes" ]]; then
    echo "drop-in present and ACTIVE (ManageForeignRoutingPolicyRules=no in effective networkd.conf)"; return 0
  fi
  echo "drop-in ${file_state}; ManageForeignRoutingPolicyRules=no active: ${active}"; return 1
}

# --------------------------------------------------------------------------- #
# Start-to-bind wait — shared by the subscription and hy2-auth port checks
# --------------------------------------------------------------------------- #
# A Type=simple unit reads `active` the moment its process is exec'd; the process
# holds its socket only later (~2s for hy2_auth, a few seconds for the subscription
# endpoint). This is the ONE implementation of waiting that window out — both port
# checks call it instead of carrying a copy each.
#
#   wait_for_listen <timeout> <interval> <probe> [probe args...]
#
# <probe> prints one line per socket that is NOT listening yet (empty = all bound)
# and returns 0. It runs once and then, only while something is still missing, again
# after each `sleep <interval>`, at most ceil(timeout/interval) more times. The cap
# is a retry COUNT rather than a wall-clock deadline: the longest wait on a host is
# the same, and a test with a stubbed `sleep` ends at once instead of spinning
# through real seconds. timeout 0 = a single probe.
#
# Results, read by the caller (which runs inside its own $(...)):
#   LISTEN_MISSING  the last probe output (empty = everything bound)
#   LISTEN_RETRIES  re-tests that ran (0 = settled on the first probe)
#   LISTEN_ELAPSED  measured wall-clock seconds from the first probe to the last
# Returns 0 iff everything is bound.
wait_for_listen() {
  local timeout="$1" interval="$2" start
  shift 2
  start=$SECONDS
  LISTEN_RETRIES=0
  LISTEN_MISSING="$("$@")"
  # The cap is evaluated only once something is missing, so on the common
  # already-bound path the timeout value is never even read (SUBSCRIPTION_BIND_WAIT
  # is not validated; this keeps it exactly as exposed as before).
  while [[ -n "$LISTEN_MISSING" ]] && (( LISTEN_RETRIES < (timeout + interval - 1) / interval )); do
    sleep "$interval"
    LISTEN_RETRIES=$(( LISTEN_RETRIES + 1 ))
    LISTEN_MISSING="$("$@")"
  done
  LISTEN_ELAPSED=$(( SECONDS - start ))
  [[ -z "$LISTEN_MISSING" ]]
}

# --------------------------------------------------------------------------- #
# All-in-one subscription endpoint (informational Phase 1 check)
# --------------------------------------------------------------------------- #
# Which of the configured ports are NOT in the current listening set. Echoes one
# description per missing port (empty output = everything is bound). The probe
# subscription_endpoint_status hands to wait_for_listen, so the start-to-bind retry
# re-runs just this part without re-reading .env or re-deriving the unit state.
subscription_missing_ports() {
  local bind_host="$1" bind_port="$2" public_port="$3" listening missing=()
  # grep reads to EOF (output discarded) so an early hit cannot SIGPIPE `ss`
  # under pipefail and make a listening port look absent.
  listening="$(ss -tln 2>/dev/null || true)"
  printf '%s\n' "$listening" | grep -E ":${bind_port}[[:space:]]" >/dev/null || missing+=("${bind_host}:${bind_port} (loopback)")
  if [[ "$public_port" != "0" ]]; then
    printf '%s\n' "$listening" | grep -E ":${public_port}[[:space:]]" >/dev/null || missing+=(":${public_port} (public HTTPS)")
  fi
  (( ${#missing[@]} > 0 )) && printf '%s\n' "${missing[@]}"
  return 0
}

# Reports whether the endpoint unit is installed/active and whether the ports it
# is configured to bind are actually listening. NEVER fatal: the feature is gated
# by SUBSCRIPTION_ENABLED (MANAGED_HOST_FILES installs the unit while it is on), and a
# host that does not run it at all is a normal, expected state. Echoes one status phrase
# and returns 0 (nothing to flag) / 1 (worth an operator's eye).
#
# A non-zero return is a `warn` line and nothing else: both call sites use
# `msg="$(subscription_endpoint_status)" && rc=0 || rc=$?`, which keeps the ERR
# trap out of it under `set -e`. tests/test_deploy_subscription_bind_wait.py drives
# that exact idiom and asserts execution continues past it.
subscription_endpoint_status() {
  local enabled bind_host bind_port public_port states active wait_s=0
  enabled="$(env_val SUBSCRIPTION_ENABLED)"
  if ! is_true "$enabled"; then
    echo "SUBSCRIPTION_ENABLED is not true — endpoint intentionally inert (INFO)"; return 0
  fi
  bind_host="$(env_or SUBSCRIPTION_BIND_HOST 127.0.0.1)"
  bind_port="$(env_or SUBSCRIPTION_BIND_PORT 8445)"
  public_port="$(env_or SUBSCRIPTION_PUBLIC_PORT 0)"
  states="$(unit_states "$SUBSCRIPTION_UNIT")"
  if ! unit_exists "$SUBSCRIPTION_UNIT"; then
    echo "SUBSCRIPTION_ENABLED=true but ${SUBSCRIPTION_UNIT} is not installed (${states}) — Phase 2 installs it and starts it the first time (MANAGED_HOST_FILES, enable=new)"
    return 1
  fi
  if ! command -v ss >/dev/null 2>&1; then
    echo "${SUBSCRIPTION_UNIT} ${states}; listening state UNKNOWN (ss not found)"; return 0
  fi
  # Start-to-bind tolerance: the process needs seconds to import services.xray +
  # bot.formatters before it binds, so an ACTIVE unit with no socket yet is the
  # normal look of a service that was just (re)started — not a fault. Re-test every
  # 2s for up to SUBSCRIPTION_BIND_WAIT seconds before saying anything. Gated on the
  # unit being active: a failed/inactive unit is never going to bind, so waiting on
  # it would only make the report slower and no more truthful.
  active="$(systemctl show -p ActiveState --value "$SUBSCRIPTION_UNIT" 2>/dev/null || true)"
  [[ "$active" == "active" ]] && wait_s="$SUBSCRIPTION_BIND_WAIT"
  if ! wait_for_listen "$wait_s" 2 subscription_missing_ports "$bind_host" "$bind_port" "$public_port"; then
    # Entries contain spaces ("127.0.0.1:8445 (loopback)"), so join by line, never
    # by word-splitting the blob.
    local -a missing_list=()
    mapfile -t missing_list <<< "$LISTEN_MISSING"
    echo "${SUBSCRIPTION_UNIT} ${states}, but NOT listening on: ${missing_list[*]}$( ((LISTEN_RETRIES)) && printf ' (still absent after %ss — the start-to-bind window has passed)' "$SUBSCRIPTION_BIND_WAIT")"
    return 1
  fi
  echo "${SUBSCRIPTION_UNIT} ${states}, listening on ${bind_host}:${bind_port}$([[ "$public_port" != "0" ]] && printf ' and :%s' "$public_port")$( ((LISTEN_RETRIES)) && printf ' (bound after %ss, start-to-bind delay)' "$LISTEN_ELAPSED")"
  return 0
}

# --------------------------------------------------------------------------- #
# Sidecar units — the other processes running the SAME deployed code
# --------------------------------------------------------------------------- #
# vpn-bot.service is not the only consumer of this checkout. Two more units run
# the same tree from their own systemd units, each holding its own long-lived
# Python process with the code loaded in memory:
#
#   ${SUBSCRIPTION_UNIT}                    subscription_server/  (GET /sub/{token})
#   ${HYSTERIA2_AUTH_SERVICE_NAME}.service  hy2_auth/             (Hysteria2 HTTP auth)
#
# Phase 2 used to restart vpn-bot ONLY, so every PR touching subscription_server/,
# hy2_auth/, services/key_bundles.py or the shared link formatters went out
# HALF-DEPLOYED: the bot served the new code while a sidecar kept serving the old
# one out of memory, and the deploy report was fully green about it. That is not a
# hypothetical — PR #281 landed at 13:56 on 2026-08-08 and the subscription
# endpoint kept returning the previous link order, with no preference marks, until
# an unrelated host reboot at 15:20 happened to restart it.
#
# The names come from the variables that ALREADY carry them ($SUBSCRIPTION_UNIT and
# the .env-derived $HY2_AUTH_SERVICE_NAME_V), never from a literal, so a host that
# renamed either unit in .env stays covered. An ABSENT unit is a normal host, not a
# fault: both features are optional. restart_sidecar_units never installs, enables or
# starts either of them (the units come from MANAGED_HOST_FILES and hy2_auth_unit_install;
# only a first install with enable=new is started, by mh_enable_new_services).
sidecar_units() {
  local hy2_auth="${HY2_AUTH_SERVICE_NAME_V:-}"
  # Phase 1 resolves this from .env (resolve_backend_units) long before the
  # snapshot runs; the fallback only keeps the function callable on its own from
  # the DEPLOY_SELFTEST seam, and reads the same .env key rather than a literal.
  [[ -n "$hy2_auth" ]] || hy2_auth="$(env_or HYSTERIA2_AUTH_SERVICE_NAME "$HY2_AUTH_DEFAULT_NAME")"
  printf '%s\n' "$SUBSCRIPTION_UNIT" "${hy2_auth}.service" | awk 'NF && !seen[$0]++'
}

# Pre-deploy ActiveState of every sidecar. Taken in Phase 1 alongside the rest of
# the pre-states (assemble_unit_set) and therefore BEFORE any mutation — that is
# the whole point: the restart decision below must be made against the host as it
# was, not as the deploy has already left it. "absent" is a first-class value here.
snapshot_sidecar_units() {
  local u st
  SIDECAR_UNITS=(); SIDECAR_PRE_ACTIVE=(); SIDECAR_REPORT=()
  readarray -t SIDECAR_UNITS < <(sidecar_units)
  for u in "${SIDECAR_UNITS[@]}"; do
    if ! unit_exists "$u"; then SIDECAR_PRE_ACTIVE[$u]="absent"; continue; fi
    st="$(systemctl is-active "$u" 2>/dev/null || true)"
    SIDECAR_PRE_ACTIVE[$u]="${st:-unknown}"
  done
}

# Probe for wait_for_listen: prints "<host>:<port>" while nothing listens on <port>.
hy2_auth_missing_port() {
  local host="$1" port="$2" listening
  # grep reads to EOF (output discarded) so an early hit cannot SIGPIPE `ss`
  # under pipefail and make a held port look absent.
  listening="$(ss -tln 2>/dev/null || true)"
  printf '%s\n' "$listening" | grep -E ":${port}[[:space:]]" >/dev/null || printf '%s:%s\n' "$host" "$port"
  return 0
}

# Post-restart liveness for the hy2-auth sidecar: is the loopback auth port
# actually held? Called only once wait_unit_active has read the unit back as
# `active` — which for this Type=simple unit means "exec'd", not "bound". hy2_auth
# needs ~2s more to hold its socket (no bot.formatters import, so far less than the
# subscription endpoint's, but not zero: the single check that used to sit
# here warned on every deploy). So the port is re-tested once a second for up to
# HY2_AUTH_BIND_TIMEOUT through the same wait_for_listen as the subscription check.
# Informational exactly like subscription_endpoint_status: echoes one phrase,
# returns 0 (fine) / 1 (worth an operator's eye), never fatal.
hy2_auth_listen_status() {
  local listen host port
  listen="$(env_or HYSTERIA2_AUTH_LISTEN 127.0.0.1:8444)"
  [[ "$listen" == *:* ]] || listen="127.0.0.1:${listen}"
  port="${listen##*:}"
  host="${listen%:*}"; host="${host#[}"; host="${host%]}"   # tolerate [::1]:8444
  [[ -n "$host" ]] || host="127.0.0.1"
  [[ -n "$port" ]] || port="8444"
  if ! command -v ss >/dev/null 2>&1; then
    echo "listening state UNKNOWN (ss not found)"; return 0
  fi
  if wait_for_listen "$HY2_AUTH_BIND_TIMEOUT" 1 hy2_auth_missing_port "$host" "$port"; then
    echo "listening on ${host}:${port}$( ((LISTEN_RETRIES)) && printf ' (bound after %ss)' "$LISTEN_ELAPSED")"
    return 0
  fi
  echo "NOT listening on ${host}:${port}$( ((HY2_AUTH_BIND_TIMEOUT > 0)) && printf ' within %ss' "$HY2_AUTH_BIND_TIMEOUT")"
  return 1
}

# Poll ActiveState until it reads `active`, for up to $2 seconds. Echoes the final
# state and returns 0 iff it went active. See SIDECAR_ACTIVE_WAIT for why this is
# not, and must not become, a second start-to-bind wait.
#
# Like wait_for_listen, the cap is a retry COUNT (one check, then at most
# ceil(timeout/2) re-checks, each after `sleep 2`), not a wall-clock deadline: the
# longest wait on a host is the same, and a test with a stubbed `sleep` ends at
# once instead of spinning `systemctl is-active` for real seconds.
wait_unit_active() {
  local u="$1" timeout="$2" tries=0 state
  while :; do
    state="$(systemctl is-active "$u" 2>/dev/null || true)"
    if [[ "$state" == "active" ]]; then printf 'active'; return 0; fi
    (( tries < (timeout + 1) / 2 )) || { printf '%s' "${state:-unknown}"; return 1; }
    sleep 2
    tries=$(( tries + 1 ))
  done
}

# Restart every sidecar that was ACTIVE before the deploy, so the new code reaches
# them too. Phase 2 calls this once vpn-bot is confirmed active AND after the
# shared-WAL ownership gate — the sidecars open the same vpn.db, so a restart on
# top of a wrong-owner DB is precisely the restart that turns a latent permission
# fault into "unable to open database file".
#
# Policy, deliberately narrow — driven off the PRE-deploy state only:
#   absent      -> skip. Neither unit is installed by deploy.sh (drift policy,
#                  unchanged here), and a modular host that runs neither is normal.
#   not active  -> skip. A unit the operator left stopped stays stopped; the deploy
#                  never starts or enables anything that was not already running.
#   active      -> restart, then require it back to active. Not coming back is a
#                  regression THIS deploy caused, so it leaves through rollback_now
#                  on the common path — the same rule the rest of UNIT_SET lives
#                  under.
# Everything else stays informational: a port that does not answer while the unit
# itself is active is a warn line, never a rollback.
restart_sidecar_units() {
  local u pre post post_rc rc msg mrc
  for u in "${SIDECAR_UNITS[@]}"; do
    pre="${SIDECAR_PRE_ACTIVE[$u]:-absent}"
    case "$pre" in
      active) ;;
      absent)
        log "  ${u}: skipped (absent — not installed on this host)"
        SIDECAR_REPORT+=("${u}: skipped (absent)")
        continue ;;
      *)
        log "  ${u}: skipped (was ${pre} before the deploy — left as it was)"
        SIDECAR_REPORT+=("${u}: skipped (was inactive)")
        continue ;;
    esac

    log "  restarting ${u} (was active before the deploy — it runs the deployed code)"
    # Recorded BEFORE the restart is asked for: from that moment the old-code process
    # may be gone (a signal mid-restart included), so a rollback must restart this unit
    # again on PREV_SHA whatever happens next — rollback_restart_sidecars.
    SIDECAR_RESTARTED+=("$u")
    # rc is reported but never trusted on its own; the state read below is what
    # decides. Kept off the ERR trap so a failure is described, not just trapped.
    systemctl restart "$u" && rc=0 || rc=$?
    post="$(wait_unit_active "$u" "$SIDECAR_ACTIVE_WAIT")" && post_rc=0 || post_rc=$?
    if (( post_rc != 0 )); then
      SIDECAR_REPORT+=("${u}: FAILED (was active before, ${post} after the restart)")
      warn "restarted by this deploy so far: ${SIDECAR_RESTARTED[*]} — the rollback restarts them again once the tree and the venv are back on ${PREV_SHA:-<unknown>}"
      rollback_now "${u} did not come back from the deploy restart: active before, ${post} after ${SIDECAR_ACTIVE_WAIT}s (systemctl restart rc=${rc}). It runs the same code as vpn-bot, so this is a regression caused by this deploy"
      # shellcheck disable=SC2317  # reached when a test replaces rollback_now
      return 1
    fi

    if [[ "$u" == "$SUBSCRIPTION_UNIT" ]]; then
      # Reuse the Phase 1 check verbatim, start-to-bind retry included.
      msg="$(subscription_endpoint_status)" && mrc=0 || mrc=$?
    else
      # Waits out hy2_auth's own (~2s) start-to-bind window, up to
      # HY2_AUTH_BIND_TIMEOUT. Both checks share wait_for_listen.
      msg="$(hy2_auth_listen_status)" && mrc=0 || mrc=$?
    fi
    if (( mrc == 0 )); then
      log "  ${u}: restarted — ${msg}"
    else
      warn "${u}: restarted, but ${msg} — informational, not a deploy failure"
    fi
    SIDECAR_REPORT+=("${u}: restarted")
  done
}

# Rollback: put every sidecar this deploy restarted back onto the restored code.
# Without it a rollback after restart_sidecar_units (a log-scan hit, a failing PR hook,
# the hy2-auth restart failing after the subscription one succeeded) left the sidecars
# running the NEW code out of memory on a host whose tree, venv and DB were back on
# PREV_SHA — the half-deployed host of 2026-08-08, produced by the rollback this time.
#
# EXACTLY the units in SIDECAR_RESTARTED: restart_sidecar_units records one the moment
# it asks systemd to restart it, so a unit that did not come back is in the list too
# (it was active before the deploy; restarting it on PREV_SHA is what puts it back). An
# absent or inactive sidecar was never restarted and is never touched here.
# The same checks as the deploy's restart: wait_unit_active, then the port —
# subscription_endpoint_status (its start-to-bind window, SUBSCRIPTION_BIND_WAIT)
# or hy2_auth_listen_status (HY2_AUTH_BIND_TIMEOUT). A unit that does not come back is a
# loud report line and nothing more: no second rollback, no retry, no loop — this IS
# the last resort. rollback() calls it after the tree, the venv, the DB and its
# ownership are back and vpn-bot was started: the deploy's own order (bot first, the
# sidecars once the shared-WAL DB is right), so they reopen the restored vpn.db.
# Prints one report line per unit; never fails, never calls rollback_now.
rollback_restart_sidecars() {
  local u post post_rc rc msg mrc
  if (( ${#SIDECAR_RESTARTED[@]} == 0 )); then
    printf 'sidecar units: none was restarted by this deploy — nothing to put back\n'
    return 0
  fi
  for u in "${SIDECAR_RESTARTED[@]}"; do
    systemctl restart "$u" >/dev/null 2>&1 && rc=0 || rc=$?
    post="$(wait_unit_active "$u" "$SIDECAR_ACTIVE_WAIT")" && post_rc=0 || post_rc=$?
    if (( post_rc != 0 )); then
      printf '!!! SIDECAR NOT RESTORED: %s did not come back after the rollback restart (%s after %ss, systemctl restart rc=%s) — it was active before the deploy — MANUAL ACTION REQUIRED: systemctl restart %s; journalctl -u %s -n 50\n' \
        "$u" "$post" "$SIDECAR_ACTIVE_WAIT" "$rc" "$u" "$u"
      continue
    fi
    if [[ "$u" == "$SUBSCRIPTION_UNIT" ]]; then
      msg="$(subscription_endpoint_status)" && mrc=0 || mrc=$?
    else
      msg="$(hy2_auth_listen_status)" && mrc=0 || mrc=$?
    fi
    if (( mrc == 0 )); then
      printf 'sidecar %s: restarted back onto %s — active; %s\n' "$u" "${PREV_SHA:-<unknown>}" "$msg"
    else
      printf 'sidecar %s: restarted back onto %s — active, but %s (informational)\n' "$u" "${PREV_SHA:-<unknown>}" "$msg"
    fi
  done
  return 0
}

# One line per sidecar for the end-of-deploy report. A half-deployed host was
# invisible precisely because the report said nothing about these units; it now
# says restarted / skipped (was inactive) / skipped (absent) for each of them.
sidecar_report_block() {
  local line
  if (( ${#SIDECAR_REPORT[@]} == 0 )); then
    printf '  sidecar units    : none\n'
    return 0
  fi
  printf '  sidecar units    :\n'
  for line in "${SIDECAR_REPORT[@]}"; do printf '    %s\n' "$line"; done
}

# --------------------------------------------------------------------------- #
# The hy2-auth unit — installed by the deploy under its live name (main server)
# --------------------------------------------------------------------------- #
# The sidecar's unit file used to be hand-installed: the repo shipped it as
# deploy/vpn-bot-hy2-auth.service, the hosts ran it as vpnbot-hy2-auth.service (the
# name of #222, kept on purpose), so every DEPLOY OK said "units skipped:
# vpn-bot-hy2-auth.service" and nothing ever compared the live file — which went
# without LimitNOFILE=65536 since that line was added to the repo. Now ONE name
# (HY2_AUTH_DEFAULT_NAME) for the repo file and every default, and the deploy installs
# HY2_AUTH_UNIT_SRC as ${HYSTERIA2_AUTH_SERVICE_NAME}.service — the .env name, so a
# host that chose another keeps it — the way it installs vpn-bot.service:
#   Phase 1  compared with the checkout (off | absent | synced | differs), the diff of a
#            differing copy shown, the candidate through systemd-analyze verify
#            (a fatal finding stops here; PHASE1_ONLY reports it); a symlink there (a
#            mask) is somebody's decision: Phase 1 stops
#   Phase 2  staged into the backup, installed verbatim (a synced copy is left as it
#            is), daemon-reload with vpn-bot.service's; restart_sidecar_units then
#            restarts the sidecar if it was active — so the new file is in effect —
#            and waits for its port (wait_for_listen). An ABSENT file is installed
#            but never enabled or started (the deploy never starts what did not run)
#   rollback the previous file back (or none), daemon-reload, the sidecar restarted
#            on PREV_SHA with it (rollback_restart_sidecars)
# Only while Hysteria2 is on (HYSTERIA2_ENABLED, no uninstall marker): otherwise the
# path is not compared, installed or touched.

hy2_auth_unit_state_text() {
  case "$HY2_AUTH_UNIT_STATE" in
    off)     echo "not managed here — Hysteria2 is not enabled (HYSTERIA2_ENABLED, or removed from this host)" ;;
    absent)  echo "not installed — Phase 2 installs ${HY2_AUTH_UNIT_SRC} there, neither enabled nor started (enable it once: systemctl enable --now ${HY2_AUTH_SERVICE_NAME_V})" ;;
    synced)  echo "matches ${HY2_AUTH_UNIT_SRC}" ;;
    differs) echo "differs from ${HY2_AUTH_UNIT_SRC} — Phase 2 installs the repo copy; the sidecar restart loads it" ;;
    symlink) echo "a symlink, not a unit file — a real deploy stops in Phase 1" ;;
    *)       echo "unknown (${HY2_AUTH_UNIT_STATE:-not scanned})" ;;
  esac
}

# Phase 1 (main path, after resolve_backend_units). Read-only.
hy2_auth_unit_phase1() {
  local root="${1%/}" src out rc
  src="${root}/${HY2_AUTH_UNIT_SRC}"
  HY2_AUTH_UNIT_DST="${SYSTEMD_UNIT_DIR}/${HY2_AUTH_SERVICE_NAME_V:-$HY2_AUTH_DEFAULT_NAME}.service"
  if [[ "${HYSTERIA2_ON:-no}" != "yes" ]]; then
    HY2_AUTH_UNIT_STATE="off"
    log "hy2-auth unit ${HY2_AUTH_UNIT_DST}: $(hy2_auth_unit_state_text)"
    return 0
  fi
  [[ -f "$src" ]] || STOP="repo_file ${HY2_AUTH_UNIT_SRC}" die "the checkout has no ${HY2_AUTH_UNIT_SRC} — the hy2-auth unit cannot be installed; nothing was changed"
  if [[ -L "$HY2_AUTH_UNIT_DST" ]]; then
    # A mask (-> /dev/null) or a link elsewhere is a decision somebody made by hand.
    HY2_AUTH_UNIT_STATE="symlink"
    phase1_stop hy2_auth_unit "$HY2_AUTH_UNIT_DST" "hy2-auth unit ${HY2_AUTH_UNIT_DST} is a symlink (-> $(readlink "$HY2_AUTH_UNIT_DST")), not a unit file — the deploy does not replace it; nothing was changed"
    return 0
  fi
  if [[ ! -e "$HY2_AUTH_UNIT_DST" ]]; then HY2_AUTH_UNIT_STATE="absent"
  elif cmp -s "$src" "$HY2_AUTH_UNIT_DST"; then HY2_AUTH_UNIT_STATE="synced"
  else HY2_AUTH_UNIT_STATE="differs"; fi
  log "hy2-auth unit ${HY2_AUTH_UNIT_DST} (HYSTERIA2_AUTH_SERVICE_NAME=${HY2_AUTH_SERVICE_NAME_V}): $(hy2_auth_unit_state_text)"
  [[ "$HY2_AUTH_UNIT_STATE" != "differs" ]] || mh_show_diff "$HY2_AUTH_UNIT_DST" "$src"
  [[ "$HY2_AUTH_UNIT_STATE" != "synced" ]] || return 0
  out="$(mh_validate_unit "$src" "$HY2_AUTH_UNIT_DST")" && rc=0 || rc=$?
  [[ -z "$out" ]] || printf '%s\n' "$out" | sed 's/^/      /'
  (( rc == 0 )) \
    || phase1_stop unit_invalid "$HY2_AUTH_UNIT_SRC" "systemd-analyze verify refuses ${HY2_AUTH_UNIT_SRC} (above) — the hy2-auth unit is not installed; nothing was changed"
  return 0
}

# Phase 2 (main path, armed, next to the vpn-bot.service install; the caller's
# daemon-reload loads it). Every failure is rollback_now.
hy2_auth_unit_install() {
  case "$HY2_AUTH_UNIT_STATE" in
    off)
      HY2_AUTH_UNIT_RESULT="not managed — Hysteria2 is not enabled here"
      return 0 ;;
    synced)
      HY2_AUTH_UNIT_RESULT="${HY2_AUTH_UNIT_DST} matches ${HY2_AUTH_UNIT_SRC} — left as it is"
      log "hy2-auth unit: ${HY2_AUTH_UNIT_RESULT}"
      return 0 ;;
    absent|differs) ;;
    *) rollback_now "hy2-auth unit: unexpected state '${HY2_AUTH_UNIT_STATE}' (Phase 1 did not scan it)"; return 1 ;;
  esac
  log "installing ${HY2_AUTH_UNIT_SRC} as ${HY2_AUTH_UNIT_DST} (verbatim; was ${HY2_AUTH_UNIT_STATE})"
  mh_selftest_fence "$HY2_AUTH_UNIT_DST"
  install -m0644 "$HY2_AUTH_UNIT_SRC" "$HY2_AUTH_UNIT_DST" \
    || rollback_now "failed to install ${HY2_AUTH_UNIT_SRC} to ${HY2_AUTH_UNIT_DST}"
  HY2_AUTH_UNIT_RESULT="${HY2_AUTH_UNIT_DST} installed from ${HY2_AUTH_UNIT_SRC} (was ${HY2_AUTH_UNIT_STATE})"
  return 0
}

# The open-files limit of the running sidecar (/proc/<MainPID>/limits): proof the
# restart put the unit's LimitNOFILE in effect. Informational, one phrase.
hy2_auth_nofile() {
  local u="${HY2_AUTH_SERVICE_NAME_V:-$HY2_AUTH_DEFAULT_NAME}.service" pid lim
  pid="$(systemctl show -p MainPID --value "$u" 2>/dev/null || true)"
  [[ "$pid" =~ ^[1-9][0-9]*$ ]] || { printf 'no running process'; return 0; }
  lim="$(awk '/^Max open files/ { print $4 "/" $5; exit }' "${PROC_DIR}/${pid}/limits" 2>/dev/null || true)"
  printf 'open files %s (soft/hard) in pid %s' "${lim:-unknown}" "$pid"
}

# DEPLOY OK line.
hy2_auth_unit_report() {
  local u="${HY2_AUTH_SERVICE_NAME_V:-$HY2_AUTH_DEFAULT_NAME}.service" st
  printf '%s' "${HY2_AUTH_UNIT_RESULT:-not scanned}"
  [[ "$HY2_AUTH_UNIT_STATE" == "off" ]] && return 0
  st="$(systemctl is-active "$u" 2>/dev/null || true)"
  printf '; %s %s' "$u" "${st:-unknown}"
  [[ "$st" == "active" ]] && printf ', %s' "$(hy2_auth_nofile)"
  return 0
}

# --------------------------------------------------------------------------- #
# Rollback — fault-tolerant, data-plane-aware, always reports
# --------------------------------------------------------------------------- #
rollback() {
  trap - ERR INT TERM HUP
  set +e
  local -a report=()
  local rc db_own_msg db_own_rc canary_msg canary_rc line
  warn "ROLLBACK: restoring PREV_SHA=${PREV_SHA:-<unknown>}"

  report+=("$(restore_tree_to "$PREV_SHA")")

  # Restore venv from the on-disk snapshot, NOT the network (R6): a network-caused
  # failure would otherwise make the venv rollback fail too. If the failure hit
  # before the venv was ever touched, there is nothing to restore.
  if [[ "$VENV_SNAPSHOT_DONE" != "1" ]]; then
    report+=("venv not modified before failure — no restore needed")
  elif [[ -x "${VENV_PREV}/bin/python" ]]; then
    rm -rf "$VENV" && mv "$VENV_PREV" "$VENV"; report+=("venv restored from snapshot: rc=$?")
    "${VENV}/bin/pip" check >/dev/null 2>&1; report+=("pip check (post-restore, informational): rc=$?")
  else
    report+=("venv snapshot MISSING (${VENV_PREV}) — venv NOT restored — MANUAL ACTION REQUIRED")
  fi

  # Snapshot control-plane config hashes BEFORE we overwrite them, to decide
  # whether the data-plane actually needs a restart.
  local xray_before awg_before
  xray_before=$(sha256_of "$XRAY_CONF"); awg_before=$(sha256_of "$AWG_CONF")

  systemctl stop "$BOT_UNIT"; report+=("stop vpn-bot: rc=$?")
  rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"
  if [[ -n "$ARCHIVE" && -f "$ARCHIVE" ]]; then
    # Single choke point: it carries --no-overwrite-dir, so the modes/owners of /,
    # /opt, /usr and /etc survive the extraction untouched. See
    # restore_archive_into_root for the 2026-07-29 archive listing that proves why.
    restore_archive_into_root "$ARCHIVE"; rc=$?; report+=("restore DB+configs+unit from archive: rc=$rc")
  else
    report+=("backup archive MISSING (${ARCHIVE:-<none>}) — DB/configs/unit NOT restored — MANUAL ACTION REQUIRED")
  fi
  # THE hole this closes: `tar -xzf ... -C /` runs as root and restores vpn.db with
  # whatever ownership the archive carries (and a root-created archive carries
  # root:root). A root-owned vpn.db makes the next open create root:root -wal/-shm
  # and kills both vpn-bot readers. So re-assert ownership, then ASSERT it — a
  # rollback that silently leaves the DB root-owned is how the readers broke.
  fix_db_perms; report+=("fix DB ownership/mode: rc=$?")
  db_own_msg="$(assert_db_ownership)" && db_own_rc=0 || db_own_rc=$?
  if (( db_own_rc == 0 )); then
    report+=("DB ownership after restore: ${db_own_msg}")
  else
    report+=("DB ownership after restore: FAIL — MANUAL ACTION REQUIRED")
    while IFS= read -r line; do [[ -n "$line" ]] && report+=("    ${line}"); done <<< "$db_own_msg"
    report+=("    fix by hand: chown -R ${DB_OWNER_USER}:${DB_OWNER_USER} $(dirname "$DB_PATH") && systemctl restart ${BOT_UNIT}")
  fi
  # The canary — the last line of defence if the extraction ever changes the mode
  # of / again (200/CHDIR for every non-root unit) or leaves the DB tree loose.
  # Runs unconditionally: on the no-archive path it still costs nothing and still
  # catches a host left broken by an earlier restore.
  canary_msg="$(assert_restore_permissions)" && canary_rc=0 || canary_rc=$?
  if (( canary_rc == 0 )); then
    report+=("restore permission canary: ${canary_msg}")
  else
    report+=("restore permission canary: FAIL — MANUAL ACTION REQUIRED")
    while IFS= read -r line; do [[ -n "$line" ]] && report+=("    ${line}"); done <<< "$canary_msg"
  fi
  # Host files (MANAGED_HOST_FILES): the archive above already carried every one
  # that existed; this removes what did not exist before, and re-applies the
  # restored state (unit enablement, sysctl values, journald, ssh).
  while IFS= read -r line; do [[ -n "$line" ]] && report+=("$line"); done < <(host_files_rollback)
  systemctl daemon-reload; report+=("daemon-reload: rc=$?")
  while IFS= read -r line; do [[ -n "$line" ]] && report+=("$line"); done < <(mtproxy_run_user_rollback)

  # Data-plane: restart a service only if its config actually changed (R1).
  dataplane_after_restore "$xray_before" "$awg_before"
  report+=("${DP_REPORT[@]}")

  systemctl start "$BOT_UNIT"; report+=("start vpn-bot: rc=$?")
  if systemctl is-active --quiet "$BOT_UNIT"; then report+=("vpn-bot is-active: yes")
  else report+=("vpn-bot is-active: NO — MANUAL ACTION REQUIRED"); fi

  # Sidecars this deploy restarted onto the new code: restarted again on the restored
  # tree + venv + DB (rollback_restart_sidecars — exactly those units, one try each).
  while IFS= read -r line; do [[ -n "$line" ]] && report+=("$line"); done < <(rollback_restart_sidecars)

  printf '\n===== ROLLBACK REPORT =====\n' >&2
  printf '  - %s\n' "${report[@]}" >&2
  printf '  data-plane restarted: %s | WARP reapplied: %s | WARP check: %s\n' \
    "$DP_RESTARTED" "$WARP_REAPPLIED" "$WARP_CHECK" >&2
  printf '===========================\n' >&2
  deploy_result_failed >&2
  exit 1
}

# The data plane after a restore of its configs — rollback() and the version rollback
# (ROLLBACK_ARCHIVE) both. $1/$2: the sha256 of XRAY_CONF / AWG_CONF BEFORE the restore.
# A service is restarted only when its config actually changed (R1). After an AWG
# restart, awg-quick down/up recreates the iface and the RemainAfterExit WARP oneshots
# will NOT reapply on their own — they are reapplied in dependency order, but ONLY those
# that were ACTIVE in the Phase 1 pre-state snapshot (U_PRE_ACTIVE): reapplying an
# oneshot that was deliberately stopped would (re)start what the operator had
# intentionally taken down. Inactive oneshots are listed, never restarted.
# Sets DP_REPORT (one line per action), DP_RESTARTED, WARP_REAPPLIED, WARP_CHECK; never
# fails (fault-tolerant, like the rollback that calls it).
DP_RESTARTED="no"; WARP_REAPPLIED="no"; WARP_CHECK="n/a"
declare -a DP_REPORT=()
dataplane_after_restore() {
  local xray_before="$1" awg_before="$2" xray_after awg_after w pre msg rc
  DP_REPORT=(); DP_RESTARTED="no"; WARP_REAPPLIED="no"; WARP_CHECK="n/a"
  xray_after=$(sha256_of "$XRAY_CONF"); awg_after=$(sha256_of "$AWG_CONF")
  if [[ "$xray_before" != "$xray_after" ]]; then
    systemctl restart "$XRAY_UNIT"; DP_REPORT+=("restart ${XRAY_UNIT} (config changed): rc=$?"); DP_RESTARTED="yes"
  else
    DP_REPORT+=("${XRAY_UNIT} not restarted (config unchanged)")
  fi
  if [[ "$awg_before" != "$awg_after" ]]; then
    systemctl restart "$AWG_UNIT"; DP_REPORT+=("restart ${AWG_UNIT} (config changed): rc=$?"); DP_RESTARTED="yes"
    for w in "${WARP_ONESHOTS[@]}"; do
      pre="${U_PRE_ACTIVE[$w]:-<not snapshotted>}"
      if [[ -n "$(unit_uninstalled_owner "$w")" ]]; then
        DP_REPORT+=("skip reapply ${w} (its protocol was removed from this host)")
      elif [[ "$pre" == "active" ]]; then
        systemctl restart "$w"; DP_REPORT+=("reapply ${w} (was active pre-deploy): rc=$?"); WARP_REAPPLIED="yes"
      else
        DP_REPORT+=("skip reapply ${w} (pre-state=${pre}; not reactivating)")
      fi
    done
    msg=$(warp_dataplane_ok); rc=$?
    if (( rc == 0 )); then WARP_CHECK="pass ($msg)"
    else WARP_CHECK="FAIL ($msg) — MANUAL ACTION REQUIRED"; fi
  else
    DP_REPORT+=("${AWG_UNIT} not restarted (config unchanged); WARP left untouched")
  fi
  return 0
}

# --------------------------------------------------------------------------- #
# Start + health poll, and the log scan of this run — the deploy's Phase 2 and the
# version rollback (ROLLBACK_ARCHIVE) run the SAME code. Armed context: every failure
# leaves through rollback_now (ERR is not inherited by functions — no errtrace).
# --------------------------------------------------------------------------- #
# Starts vpn-bot and waits for is-active (HEALTH_TIMEOUT, replaces a blind sleep).
# Sets DEPLOY_START and LOG_OFFSET — the byte offset of bot.log BEFORE the start, so
# the post-start scan reads only what the new process appends (collect_bot_log_tail).
bot_start_health_poll() {
  local deadline nrestarts
  DEPLOY_START="$(date '+%Y-%m-%d %H:%M:%S')"
  LOG_OFFSET="$(file_size "$BOT_LOG")"
  step restart
  log "starting vpn-bot (bot.log offset=${LOG_OFFSET})"
  systemctl start "$BOT_UNIT" || { rollback_now "systemctl start ${BOT_UNIT} failed"; return 1; }
  deadline=$(( SECONDS + HEALTH_TIMEOUT ))
  until systemctl is-active --quiet "$BOT_UNIT"; do
    (( SECONDS < deadline )) || { rollback_now "vpn-bot did not become active within ${HEALTH_TIMEOUT}s"; return 1; }
    sleep 2
  done
  # One read right after is-active: this only catches a unit that was ALREADY looping
  # (e.g. left flapping by a previous deploy). It cannot see a bot that is about to
  # die, because under Type=simple is-active goes true at fork, before main.py has
  # imported anything, and the first crash has not happened yet.
  nrestarts="$(systemctl show -p NRestarts --value "$BOT_UNIT" 2>/dev/null || true)"
  [[ "$nrestarts" == "0" ]] || { rollback_now "vpn-bot restart-loop detected (NRestarts=${nrestarts})"; return 1; }
  bot_stay_up_window || return 1
  log "vpn-bot active and stayed up ${HEALTH_SETTLE}s (NRestarts=0)"
}

# The stay-up window after is-active (HEALTH_SETTLE seconds, polled every 2 s): the bot
# must stay `active` with NRestarts=0 the whole time. Without it a build that dies at
# start — an import error, a refused config, anything before the first log line — passed
# the health poll whenever the deploy carried no migration: is-active was already true,
# NRestarts was read before the first crash, and verify_schema_migration's first poll
# saw the target schema and ended before the bot died (found by the CI rollback drill).
# HEALTH_SETTLE > the unit's RestartSec=5, so a crash shows by the end of the window as
# `activating` (auto-restart), `failed`, or a counted restart. A crash later than that,
# while migrations run, is verify_schema_migration's per-poll bot_crash_loop_reason.
bot_stay_up_window() {
  local polls i state restarts
  [[ "$HEALTH_SETTLE" =~ ^[0-9]+$ ]] || HEALTH_SETTLE=15
  polls=$(( (HEALTH_SETTLE + 1) / 2 ))
  for (( i = 0; i < polls; i++ )); do
    sleep 2
    state="$(systemctl is-active "$BOT_UNIT" 2>/dev/null || true)"
    restarts="$(systemctl show -p NRestarts --value "$BOT_UNIT" 2>/dev/null || true)"
    [[ "$state" == "active" && "$restarts" == "0" ]] && continue
    warn "vpn-bot did not stay up after the start (is-active=${state:-unknown}, NRestarts=${restarts:-unknown}) — last ${CRASH_JOURNAL_LINES} journal lines of ${BOT_UNIT} follow"
    bot_journal_tail "$CRASH_JOURNAL_LINES" >&2
    rollback_now "vpn-bot did not stay up for ${HEALTH_SETTLE}s after the start (is-active=${state:-unknown}, NRestarts=${restarts:-unknown}); see the journal tail above for the real error"
    return 1
  done
  return 0
}

# Log scan for this run only (content-based, allowlist-filtered). PRIMARY source:
# bot.log tail (the bot logs to a file, not journald), read by byte offset with
# rotation handling. SECONDARY source: the journal, which still catches interpreter
# crashes / systemd messages that never reach bot.log.
post_start_log_scan() {
  local file_hits journal_scan journal_hits
  file_hits="$(collect_bot_log_tail "$LOG_OFFSET" | scan_text_for_errors)"
  journal_scan="$(journalctl -u "$BOT_UNIT" --since "$DEPLOY_START" --no-pager -o cat 2>/dev/null || true)"
  journal_hits="$(printf '%s\n' "$journal_scan" | scan_text_for_errors)"
  if [[ -n "$file_hits" ]]; then
    warn "error signatures in ${BOT_LOG} since deploy (bytes > offset ${LOG_OFFSET}):"
    printf '%s\n' "$file_hits" | sed 's/^/    /' >&2
  fi
  if [[ -n "$journal_hits" ]]; then
    warn "error signatures in vpn-bot journal since deploy:"
    printf '%s\n' "$journal_hits" | sed 's/^/    /' >&2
  fi
  if [[ -n "$file_hits" || -n "$journal_hits" ]]; then
    rollback_now "vpn-bot logged errors after start (bot.log and/or journal)"
    return 1
  fi
  log "log scan clean (bot.log tail + journal)"
}

# Post-state regression for the rest of UNIT_SET (assemble_unit_set's pre-state): a unit
# that was active before and is not now rolls back. The rescue bot does not: it is there for
# when the main bot is down, no reason to take a good update back (docs/rescue-bot.md).
unit_set_regression_check() {
  local u class t pre post
  for u in "${UNIT_SET[@]}"; do
    [[ "$u" == "$BOT_UNIT" ]] && continue
    class="${U_CLASS[$u]:-}"; [[ -n "$class" ]] || continue   # skipped/not installed
    t="${U_TARGET[$u]}"
    pre="${U_PRE_ACTIVE[$u]}"
    post="$(systemctl is-active "$t" 2>/dev/null || true)"
    case "$class" in
      state-only)
        log "  ${u}: state-only check (is-active=${post}; data-plane not probed here)"
        if [[ "$pre" == "active" && "$post" != "active" ]]; then
          rollback_now "${u} regressed: active -> ${post}"; return 1
        fi
        ;;
      oneshot-no-timer)
        log "  ${u}: oneshot without a timer — not health-checked"
        ;;
      timer|regular)
        if [[ "$pre" == "active" && "$post" != "active" && "$u" == "$RESCUE_UNIT" ]]; then
          warn "${t}: was active before the deploy, now ${post} — the update stays; «🛟» in the bot shows its state"
        elif [[ "$pre" == "active" && "$post" != "active" ]]; then
          rollback_now "${t} regressed: was active before deploy, now ${post}"; return 1
        elif [[ "$pre" != "active" && "$post" != "active" ]]; then
          warn "${t}: was ${pre} before and ${post} after — pre-existing, not caused by this deploy"
        else
          log "  ${t}: OK (${pre} -> ${post})"
        fi
        ;;
    esac
  done
  return 0
}

# helper-nonroot: live post-start validation (run dir writable, sudo reachable).
nonroot_post_start_check() {
  [[ "$MODE" == "helper-nonroot" ]] || return 0
  python3 -I "deploy/check-nonroot-helper-mode.py" --mode post-start --repo "$APP_DIR" \
    --unit "$SYSTEM_UNIT" --sudoers "$SUDOERS_FILE" --db "$DB_PATH" \
    || { rollback_now "helper-nonroot post-start validation failed"; return 1; }
  return 0
}

# =========================================================================== #
# VERSION ROLLBACK (ROLLBACK_ARCHIVE, main) — docs/version-rollback.md
# =========================================================================== #
# Back to the revision a deploy backup was taken from. Phase 1 below (read-only: the
# archive, its facts, the verdict, the plan); Phase 2 is the inline block after the
# DEPLOY_SELFTEST seam — the deploy's own Phase 2 shape (traps armed, a backup of the
# CURRENT state first so a failure is plain rollback()), with these differences:
#   tree     -> RB_SHA on local main (pin_tree_to_main), not origin/main
#   venv     .venv.prev snapshot as in a deploy, then the TARGET's requirements
#   restore  version_rollback_restore: the units from the chosen archive, and — RB_DB =
#            restore only — the DB and the files that mirror it (VR_DATA_PATHS)
#   no       fetch, test gate, helper/unit/host-file install: none of it is this
#            revision's to undo (rollback() leaves helpers and host files alone too)
# Everything after the restore is the deploy's: daemon-reload, the data plane when a
# config changed (dataplane_after_restore), bot_start_health_poll, the unit regression,
# the schema gate (the target's CURRENT_SCHEMA_VERSION), the DB ownership gate, the
# sidecars, post_start_log_scan.
RB_ARCHIVE=""; RB_SHA=""; RB_DB=""; RB_VERDICT=""; RB_REASON=""; RB_CODE_SCHEMA=""; RB_LIVE_SCHEMA=""
BK_SHA=""; BK_SCHEMA=""; BK_CREATED=""; BK_SOURCE=""
# The files that mirror the DB: restored WITH it, never without it (a DB of the backup's
# time next to configs of today would be two different sets of keys). A protocol removed
# from the host since (its uninstall marker) does not get its config back.
version_rollback_data_paths() {
  printf '%s\n' "$DB_PATH" "$ENV_FILE"
  proto_uninstalled xray    || printf '%s\n' "$XRAY_CONF"
  proto_uninstalled awg     || printf '%s\n' "$AWG_CONF"
  proto_uninstalled mtproto || printf '%s\n' "$MTPROXY_DIR"
  return 0
}

# Why the verdict is no, in words (one line, for die and the wizard's log).
rollback_refusal_text() {
  local short="${BK_SHA:0:12}"
  case "$RB_REASON" in
    unknown_version) printf 'the revision this backup holds is unknown: it has no .meta and the reflog does not reach back to its time' ;;
    missing_commit)  printf 'the revision this backup holds (%s) is not a commit of this checkout' "$short" ;;
    current)         printf 'the backup holds the revision that runs now (%s) — nothing to roll back' "$short" ;;
    not_older)       printf '%s is not behind HEAD — a rollback only goes back (forward is a deploy: scripts/redeploy.sh, «Обновить бота»)' "$short" ;;
    schema_unknown)  printf 'the schema of %s or of the live DB cannot be read — refusing to guess whether the DB must go back' "$short" ;;
    schema_newer)    printf '%s targets schema %s, above the live %s — not a rollback' "$short" "$RB_CODE_SCHEMA" "$RB_LIVE_SCHEMA" ;;
    schema_mismatch) printf '%s targets schema %s, but the DB in this backup is at %s — it cannot serve that code' "$short" "$RB_CODE_SCHEMA" "${BK_SCHEMA:-unknown}" ;;
    *)               printf 'refused (%s)' "${RB_REASON:-unknown}" ;;
  esac
}

# ROLLBACK_ARCHIVE -> RB_ARCHIVE, the facts and the verdict (die on a refusal). Read-only.
version_rollback_resolve() {
  local name="$ROLLBACK_ARCHIVE" listing member
  [[ "$name" =~ ^backup-[0-9a-f]{7,40}-[0-9]{8}T[0-9]{6}\.tar\.gz$ ]] \
    || STOP="rollback_archive ${BACKUP_DIR}" die "ROLLBACK_ARCHIVE='${name}' is not the name of a deploy backup (backup-<tag>-<YYYYmmddTHHMMSS>.tar.gz in ${BACKUP_DIR}); nothing was changed"
  RB_ARCHIVE="${BACKUP_DIR%/}/${name}"
  [[ -f "$RB_ARCHIVE" && ! -L "$RB_ARCHIVE" ]] \
    || STOP="rollback_archive ${RB_ARCHIVE}" die "no deploy backup ${RB_ARCHIVE} (rotated away?) — nothing was changed"
  listing="$(tar -tzf "$RB_ARCHIVE" 2>/dev/null)" \
    || STOP="rollback_archive ${RB_ARCHIVE}" die "${RB_ARCHIVE} is not a readable tar.gz — nothing was changed"
  backup_facts "$RB_ARCHIVE"
  RB_LIVE_SCHEMA="$(schema_version)"
  rollback_verdict "$RB_LIVE_SCHEMA"
  [[ "$RB_VERDICT" == "yes" ]] || STOP="rollback_refused ${RB_ARCHIVE}" die "version rollback refused: $(rollback_refusal_text); nothing was changed"
  RB_SHA="$BK_SHA"
  member="./${SYSTEM_UNIT#/}"
  printf '%s\n' "$listing" | grep -Fx "$member" >/dev/null \
    || STOP="rollback_archive ${RB_ARCHIVE}" die "${RB_ARCHIVE} holds no ${SYSTEM_UNIT} — not a deploy backup of this host; nothing was changed"
  if [[ "$RB_DB" == "restore" ]]; then
    member="./${DB_PATH#/}"
    printf '%s\n' "$listing" | grep -Fx "$member" >/dev/null \
      || STOP="rollback_archive ${RB_ARCHIVE}" die "${RB_ARCHIVE} holds no ${DB_PATH} although the DB must go back (schema ${RB_LIVE_SCHEMA} -> ${RB_CODE_SCHEMA}); nothing was changed"
  fi
  TAG="$(git rev-parse --short "$RB_SHA")"
  return 0
}

# The members of the chosen archive the restore takes, one per line: every unit file it
# holds of vpn-bot.service and the hy2-auth unit, plus the DB set when RB_DB = restore.
version_rollback_members() {
  local listing p want
  listing="$(tar -tzf "$RB_ARCHIVE" 2>/dev/null || true)"
  {
    printf '%s\n' "$SYSTEM_UNIT"
    # The hy2-auth unit only while Hysteria2 is on here (the deploy's own rule).
    if [[ "${HYSTERIA2_ON:-no}" == "yes" && -n "${HY2_AUTH_UNIT_DST:-}" ]]; then printf '%s\n' "$HY2_AUTH_UNIT_DST"; fi
    if [[ "$RB_DB" == "restore" ]]; then version_rollback_data_paths; fi
  } | while IFS= read -r p; do
    [[ -n "$p" ]] || continue
    want="./${p#/}"
    # GNU tar lists a directory member with a trailing slash (the MTProxy dir).
    if printf '%s\n' "$listing" | grep -Fx -e "$want" -e "${want}/" >/dev/null; then printf '%s\n' "$want"; fi
  done || true
  return 0
}

# The archive's vpn-bot.service, extracted to a temp file (for the model check and the
# plan's diff); prints its path, empty when it cannot. The caller removes its directory.
version_rollback_unit_copy() {
  local tmp
  tmp="$(mktemp -d)" || return 0
  if tar -xzf "$RB_ARCHIVE" -C "$tmp" "./${SYSTEM_UNIT#/}" >/dev/null 2>&1; then
    printf '%s' "${tmp}/${SYSTEM_UNIT#/}"
  else
    rm -rf "$tmp"
  fi
  return 0
}

# Phase 2's restore from the chosen archive (armed: every failure is rollback_now).
# Through restore_archive_into_root — the ONE extraction into / (--no-overwrite-dir) —
# with the member list, then the DB's ownership and the restore canary exactly as
# rollback() checks them (here a failure rolls back instead of being reported).
version_rollback_restore() {
  local -a members=()
  local msg rc
  readarray -t members < <(version_rollback_members)
  (( ${#members[@]} > 0 )) || { rollback_now "nothing to restore from ${RB_ARCHIVE}"; return 1; }
  if [[ "$RB_DB" == "restore" ]]; then
    rm -f "${DB_PATH}-wal" "${DB_PATH}-shm"
  fi
  log "restoring from ${RB_ARCHIVE}: ${members[*]}"
  restore_archive_into_root "$RB_ARCHIVE" "${members[@]}" \
    || { rollback_now "extracting ${members[*]} from ${RB_ARCHIVE} failed"; return 1; }
  if [[ "$RB_DB" == "restore" ]]; then
    fix_db_perms || { rollback_now "fixing the restored DB's ownership failed"; return 1; }
    msg="$(assert_db_ownership)" && rc=0 || rc=$?
    if (( rc != 0 )); then
      printf '%s\n' "$msg" | sed 's/^/    /' >&2
      rollback_now "the restored DB's ownership is wrong (above)"; return 1
    fi
    log "  restored DB: ${msg}"
  fi
  msg="$(assert_restore_permissions)" && rc=0 || rc=$?
  if (( rc != 0 )); then
    printf '%s\n' "$msg" | sed 's/^/    /' >&2
    rollback_now "the restore permission canary failed (above)"; return 1
  fi
  log "  restore permission canary: ${msg}"
  return 0
}

# Phase 1 of the version rollback (after the lock): the facts, the gates, the plan.
# Can the prod venv run the bot at all? Its interpreter, and the packages main.py cannot start
# without (a deleted or half-copied site-packages leaves pip's metadata behind: «pip check» is
# content with it), and the TLS context of its first request: pip does not put a lost cacert.pem
# back into a certifi of the same version.
prod_venv_works() {
  [[ -x "${VENV}/bin/python" ]] || return 1
  "${VENV}/bin/python" -I -c 'import aiogram, aiohttp, aiosqlite, certifi, cryptography, dotenv, qrcode, tzdata' >/dev/null 2>&1 \
    && venv_ssl_probe "$VENV" >/dev/null
}

version_rollback_phase1() {
  local unit_copy archive_user commits n avail_app need_app avail_bak
  step fetch
  log "version rollback: ${ROLLBACK_ARCHIVE} (no fetch — the revision is in the checkout)"
  version_rollback_resolve
  BRANCH_BEFORE="$(current_branch)"
  BRANCH_BLOCKER="$(branch_blocker)"
  [[ -z "$BRANCH_BLOCKER" ]] \
    || STOP="branch_held ${BRANCH_BLOCKER}" die "local ${DEPLOY_BRANCH} is checked out in another worktree (${BRANCH_BLOCKER}) — the rollback cannot put the live tree on it; nothing was changed"
  refuse_dirty_tree
  # A venv that does not work is a reason FOR this rollback (docs/rescue-bot.md): it is built
  # anew in phase 2. The forward deploy still refuses one (a new commit is no cure for it).
  RB_VENV_NEW=0
  if ! prod_venv_works; then
    ensure_python_venv
    RB_VENV_NEW=1
    log "the prod venv ${VENV} does not work — the rollback builds it anew"
  fi
  need_app=$(( 1073741824 + $({ du -sb "$VENV" 2>/dev/null || true; } | awk '{n=$1} END {print n+0}') ))   # no venv at all: 0
  avail_app=$(fs_avail_bytes "$APP_DIR")
  (( avail_app > need_app )) || STOP="disk_space ${APP_DIR}" die "insufficient space on ${APP_DIR} FS: need >$((need_app/1024/1024))MiB, have $((avail_app/1024/1024))MiB"
  avail_bak=$(fs_avail_bytes "$BACKUP_DIR")
  (( avail_bak > 1073741824 )) || STOP="disk_space ${BACKUP_DIR}" die "insufficient space on ${BACKUP_DIR} FS: need >1GiB, have $((avail_bak/1024/1024))MiB"
  LOG_DIR="$(env_val LOG_DIR)"; [[ -n "$LOG_DIR" ]] || LOG_DIR="/opt/vpn-service/logs"
  [[ -d "$LOG_DIR" ]] || STOP="log_dir ${LOG_DIR}" die "LOG_DIR ${LOG_DIR} does not exist — the post-start log scan would read nothing"
  BOT_LOG="${LOG_DIR}/bot.log"

  step tests
  step_skip tests "a version rollback goes back to a revision this host ran — its tests are not run again"
  step checks
  # The privilege model: the archive's unit is the one the target ran with.
  unit_copy="$(version_rollback_unit_copy)"
  [[ -n "$unit_copy" ]] || STOP="rollback_archive ${RB_ARCHIVE}" die "cannot read the unit from the backup ${RB_ARCHIVE} (${SYSTEM_UNIT}); nothing was changed"
  archive_user="$(unit_val "$unit_copy" User)"; [[ -n "$archive_user" ]] || archive_user="root"
  INSTALLED_USER="$(unit_val "$SYSTEM_UNIT" User)"; [[ -n "$INSTALLED_USER" ]] || INSTALLED_USER="root"
  INCOMING_USER="$archive_user"
  if [[ "$INCOMING_USER" == "root" ]]; then MODE="api-root"; else MODE="helper-nonroot"; fi
  if [[ "$INSTALLED_USER" != "$INCOMING_USER" && "$ALLOW_MODEL_SWITCH" != "1" ]]; then
    rm -rf "${unit_copy%/"${SYSTEM_UNIT#/}"}"
    STOP="model_switch ${RB_ARCHIVE}" die "the backup's ${SYSTEM_UNIT} runs as User=${INCOMING_USER}, the installed one as User=${INSTALLED_USER} — a model switch is not a rollback; nothing was changed"
  fi
  resolve_backend_units
  HY2_AUTH_UNIT_DST="${SYSTEMD_UNIT_DIR}/${HY2_AUTH_SERVICE_NAME_V:-$HY2_AUTH_DEFAULT_NAME}.service"
  # The pre-state the data plane's reapply and the regression check read — from the
  # CURRENT checkout's unit lists (WT is only borrowed: cleanup never sees it set).
  WT="$APP_DIR"; assemble_unit_set; WT=""
  snapshot_sidecar_units

  readarray -t commits < <(git log --oneline --no-decorate --max-count=20 "${RB_SHA}..HEAD" 2>/dev/null || true)
  n="$(git rev-list --count "${RB_SHA}..HEAD" 2>/dev/null || echo '?')"
  printf '\n===== ROLLBACK PLAN =====\n'
  printf '  running          : %s (schema %s)\n' "$(git rev-parse --short HEAD)" "${RB_LIVE_SCHEMA:-?}"
  printf '  back to          : %s %s (schema %s)\n' "$TAG" "$(git log -1 --format=%s "$RB_SHA" 2>/dev/null | cut -c1-80)" "$RB_CODE_SCHEMA"
  printf '  backup           : %s (taken %s; version from %s)\n' "$RB_ARCHIVE" "${BK_CREATED:-?}" "$BK_SOURCE"
  printf '  commits undone   : %s\n' "$n"
  (( ${#commits[@]} == 0 )) || printf '    %s\n' "${commits[@]}"
  if [[ "$RB_DB" == "restore" ]]; then
    printf '  database         : RESTORED from the backup (schema %s -> %s), with .env, the Xray/AWG configs and the MTProxy dir\n' \
      "$RB_LIVE_SCHEMA" "$RB_CODE_SCHEMA"
    printf '  !! DATA LOSS     : every record written after %s (keys, users, payments, settings) is gone\n' "${BK_CREATED:-?}"
  else
    printf '  database         : KEPT — the target runs schema %s, as now; nothing is lost\n' "$RB_CODE_SCHEMA"
  fi
  printf '  model            : %s (User=%s)\n' "$MODE" "$INCOMING_USER"
  if cmp -s "$unit_copy" "$SYSTEM_UNIT"; then
    printf '  %s : the backup'"'"'s copy equals the installed one\n' "$SYSTEM_UNIT"
  else
    printf '  %s : the backup'"'"'s copy differs from the installed one — it goes back:\n' "$SYSTEM_UNIT"
    diff -u "$SYSTEM_UNIT" "$unit_copy" 2>/dev/null | sed -n '3,40p' | sed 's/^/      /' || true
  fi
  rm -rf "${unit_copy%/"${SYSTEM_UNIT#/}"}"
  printf '  venv             : the target'"'"'s requirements.txt + constraints.txt (pip); the live venv is kept in %s until the end\n' "$VENV_PREV"
  printf '  left as they are : /usr/local/sbin helpers, host files, the other units (as after a deploy rollback)\n'
  printf '=========================\n\n'
  return 0
}

# --------------------------------------------------------------------------- #
# Shared-WAL DB ownership (see scripts/vpn-bot-db-perms for the full rationale)
# --------------------------------------------------------------------------- #
# vpn-bot.service may run as root, but vpnbot-hy2-auth.service and
# vpn-bot-subscription.service run as ${DB_OWNER_USER} and open the SAME vpn.db in
# WAL mode. SQLite's robustFchown() gives the -wal/-shm sidecars the owner of the
# MAIN DB FILE, so vpn.db must belong to ${DB_OWNER_USER} whichever user the bot
# runs as — a root-owned vpn.db produces root:root sidecars and both readers die
# with "unable to open database file". This is a DB-file ownership rule, not a
# change to who runs what: the privilege model is untouched.
DB_OWNER_USER="${DB_OWNER_USER:-vpn-bot}"

# The modes the contract requires. ONE definition for deploy.sh: fix_db_perms()
# applies them, assert_restore_permissions() verifies them, and the backup staging
# bakes the dir mode into the archive it builds. Must stay in step with
# DIR_MODE/FILE_MODE in scripts/vpn-bot-db-perms.
DB_DIR_MODE="0700"
DB_FILE_MODE="0600"

# The owner every DB file must end up with: the shared-WAL reader user when it
# exists on this host, else the installed unit's user, else root (a host with no
# non-root readers at all). ONE definition — fix_db_perms(), the staged sqlite
# snapshot in the backup and the restore canary all call this, so the reader-user
# rule cannot drift between the places that need it. Never returns root:root while
# ${DB_OWNER_USER} exists: handing a restored vpn.db back to root is what killed
# the readers on 2026-07-29.
db_target_owner() {
  if id -u "$DB_OWNER_USER" >/dev/null 2>&1; then
    printf '%s:%s' "$DB_OWNER_USER" "$DB_OWNER_USER"
  elif [[ -n "${INSTALLED_USER:-}" && "$INSTALLED_USER" != "root" ]]; then
    printf '%s:%s' "$INSTALLED_USER" "$INSTALLED_USER"
  else
    printf 'root:root'
  fi
}

# Files whose ownership/mode the shared-WAL contract covers. -wal/-shm are absent
# on a cleanly-closed DB, and vpn.db itself is absent on a first-run host; callers
# skip what does not exist rather than creating it.
db_perms_targets() {
  printf '%s\n' "$(dirname "$DB_PATH")" "$DB_PATH" "${DB_PATH}-wal" "${DB_PATH}-shm"
}

# Same guard as the helper: an empty/rootish DB_PATH must never reach chown/chmod.
db_path_is_sane() {
  [[ -n "${DB_PATH:-}" && "$DB_PATH" == /* && "$DB_PATH" != "/" && "$DB_PATH" != */ ]] || return 1
  [[ "$DB_PATH" != *..* ]] || return 1
  [[ "$(dirname "$DB_PATH")" != "/" ]] || return 1
  return 0
}

# The vpn-bot-db-perms copy fix_db_perms runs: the one next to this deploy.sh in
# its own checkout (what a test or a deploy run from the tree sources), else the
# installed `required` helper (a deploy.sh copied to /run by redeploy.sh has no
# sibling), else the live checkout's.
db_perms_helper() {
  local here candidate
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" 2>/dev/null && pwd)" || here=""
  for candidate in "${here:+${here}/vpn-bot-db-perms}" /usr/local/sbin/vpn-bot-db-perms \
                   "${APP_DIR}/scripts/vpn-bot-db-perms"; do
    [[ -n "$candidate" && -f "$candidate" ]] && { printf '%s' "$candidate"; return 0; }
  done
  return 1
}

# The data dir belongs to the reader user, so anything running as it (the
# internet-facing subscription endpoint among them) can swap vpn.db, a sidecar or
# the dir itself for a symlink — `vpn.db-wal -> /etc/sudoers.d/x`. A root
# `chown`/`chmod` without -h follows it and hands the target to vpn-bot. So this
# never chowns or chmods itself: it runs scripts/vpn-bot-db-perms, the helper
# vpn-bot.service already runs as ExecStartPre, which refuses a symlink anywhere
# among the targets before the first change (exit 2, nothing touched), changes
# owners with `chown -h` and modes as the owner (setpriv). Same targets, owner
# (db_target_owner) and modes (DB_DIR_MODE/DB_FILE_MODE = its DIR_MODE/FILE_MODE)
# as before; DB_PATH comes from here, not from its .env lookup.
fix_db_perms() {
  db_path_is_sane || { warn "DB_PATH='${DB_PATH:-}' is not a sane absolute DB path — NOT touching ownership"; return 1; }
  local owner helper
  owner="$(db_target_owner)"
  helper="$(db_perms_helper)" || { warn "vpn-bot-db-perms not found — NOT touching ownership"; return 1; }
  DB_PATH="$DB_PATH" DB_PERMS_OWNER="$owner" DB_PERMS_DATA_ROOT="$(dirname "$DB_PATH")" \
    DB_PERMS_ENV_FILE=/dev/null bash "$helper" \
    || { warn "vpn-bot-db-perms refused or failed (rc=$?) — DB ownership NOT changed (a symlink among $(dirname "$DB_PATH"), vpn.db, -wal, -shm?)"; return 1; }
  return 0
}

# Post-deploy / post-restore gate: the data dir, vpn.db and any -wal/-shm sidecar
# MUST belong to ${DB_OWNER_USER}. Prints one line per mismatch (path, actual
# owner, expected owner) and returns 1, so callers can route it through the
# existing rollback path with a message an operator can act on directly.
assert_db_ownership() {
  local p owner bad=()
  db_path_is_sane || { echo "DB_PATH='${DB_PATH:-}' is not a sane absolute DB path"; return 1; }
  if ! id -u "$DB_OWNER_USER" >/dev/null 2>&1; then
    echo "user '${DB_OWNER_USER}' does not exist on this host — no non-root readers, ownership check skipped"
    return 0
  fi
  while IFS= read -r p; do
    [[ -e "$p" ]] || continue     # absent -wal/-shm (closed DB) / first-run vpn.db
    owner="$(stat -c '%U:%G' "$p" 2>/dev/null || true)"
    [[ "$owner" == "${DB_OWNER_USER}:${DB_OWNER_USER}" ]] \
      || bad+=("${p} is owned by ${owner:-<unreadable>}, expected ${DB_OWNER_USER}:${DB_OWNER_USER}")
  done < <(db_perms_targets)
  if [[ ${#bad[@]} -gt 0 ]]; then
    printf '%s\n' "${bad[@]}"
    return 1
  fi
  echo "data dir + vpn.db + sidecars owned by ${DB_OWNER_USER}:${DB_OWNER_USER}"
  return 0
}

# --------------------------------------------------------------------------- #
# Unpacking a backup into / — and the canary that watches it
# --------------------------------------------------------------------------- #
# CONFIRMED ROOT CAUSE OF THE 2026-07-29 OUTAGE. The backup archive a previous
# deploy had written carried its own staging root as a member:
#
#   drwx------ root/root       0  ./                            <- mktemp -d mode
#   drwxr-xr-x root/root       0  ./opt/vpn-service/data/
#   -rw-r--r-- root/root  602112  ./opt/vpn-service/data/vpn.db
#
# `tar -p -xzf … -C /` runs as root and applies the "./" member's metadata to the
# extraction target — i.e. to / ITSELF. The rollback therefore did `chmod 700 /`,
# and every non-root unit died with status=200/CHDIR. The same extraction put
# vpn.db back as root:root 0644: world-readable secrets, and root-owned -wal/-shm
# on the next open, which is what breaks the vpn-bot readers.
#
# Three independent defences, in the order they act:
#   1. the archive is built correctly at the SOURCE (see the staging section: an
#      explicit 0755 staging root, the data dir at ${DB_DIR_MODE}, the sqlite
#      snapshot pre-chowned to the reader user at ${DB_FILE_MODE});
#   2. --no-overwrite-dir on every extraction into / (below), so the metadata of
#      directories that ALREADY exist — /, /opt, /usr, /etc — is never touched,
#      whatever the archive claims;
#   3. assert_restore_permissions(), which refuses to let a restore finish quietly
#      if 1 and 2 both failed — e.g. an archive built before this fix, unpacked by
#      a future deploy.sh that lost the flag.
#
# EVERY extraction of a backup into / goes through this one function so the flag
# cannot be forgotten in a second call site; a static test asserts that any
# tar-extract-into-/ in the tree carries --no-overwrite-dir.
#
# --no-overwrite-dir = "preserve metadata of existing directories". It is
# LOAD-BEARING, NOT COSMETIC: without it a single 0700 directory member in a
# stale archive takes the whole host down. Do not remove it.
restore_archive_into_root() {
  # $2...: the members to extract (the version rollback's chosen ones); none = all.
  local archive="$1"
  shift
  tar -p --no-overwrite-dir --xattrs --acls -xzf "$archive" -C / "$@"
}

# Directories a non-root unit must be able to TRAVERSE to reach the DB: "/" and
# every ancestor of the data dir. The data dir itself is deliberately owner-only
# (${DB_DIR_MODE}) and is checked as an owner+mode target instead, not here.
restore_traverse_dirs() {
  local d
  d="$(dirname "$DB_PATH")"
  while [[ -n "$d" && "$d" != "/" && "$d" != "." ]]; do
    d="$(dirname "$d")"
    printf '%s\n' "$d"
  done
}

# The canary (defence 3 above). Verifies what a restore must never have changed:
#   - others keep their traverse bit on / and on every ancestor of the data dir
#     (losing it on / is the 200/CHDIR outage);
#   - the data dir is ${DB_DIR_MODE} and vpn.db / -wal / -shm are ${DB_FILE_MODE},
#     all owned by $(db_target_owner).
# Prints one line per mismatch and returns 1. It REPORTS, it never repairs /: a
# deploy script that chmods / by itself is the very class of bug that caused the
# outage, so the operator gets the exact command instead.
assert_restore_permissions() {
  local d p entry want_mode mode owner expect_owner data_dir bad=()
  db_path_is_sane || { echo "DB_PATH='${DB_PATH:-}' is not a sane absolute DB path"; return 1; }
  while IFS= read -r d; do
    [[ -d "$d" ]] || continue
    mode="$(stat -c '%a' "$d" 2>/dev/null || true)"
    if [[ -z "$mode" ]]; then
      bad+=("${d}: mode unreadable — cannot verify the traverse bit")
    elif (( (0${mode} & 0001) == 0 )); then
      bad+=("${d} is mode 0${mode} — others cannot traverse it, so every non-root unit fails with status=200/CHDIR (this is the 2026-07-29 outage); fix by hand: chmod o+rx ${d}")
    fi
  done < <(restore_traverse_dirs)

  data_dir="$(dirname "$DB_PATH")"
  expect_owner="$(db_target_owner)"
  # "<path>|<expected mode>"; an absent entry is skipped (cleanly-closed DB has no
  # -wal/-shm, a first-run host has no vpn.db).
  for entry in "${data_dir}|${DB_DIR_MODE}" "${DB_PATH}|${DB_FILE_MODE}" \
               "${DB_PATH}-wal|${DB_FILE_MODE}" "${DB_PATH}-shm|${DB_FILE_MODE}"; do
    p="${entry%%|*}"; want_mode="${entry##*|}"
    [[ -e "$p" ]] || continue
    mode="$(stat -c '%a' "$p" 2>/dev/null || true)"
    owner="$(stat -c '%U:%G' "$p" 2>/dev/null || true)"
    if [[ -z "$mode" ]]; then
      bad+=("${p}: mode unreadable, expected ${want_mode}")
    elif [[ "0${mode}" != "$want_mode" ]]; then
      bad+=("${p} is mode 0${mode}, expected ${want_mode}")
    fi
    [[ "$owner" == "$expect_owner" ]] \
      || bad+=("${p} is owned by ${owner:-<unreadable>}, expected ${expect_owner}")
  done

  if [[ ${#bad[@]} -gt 0 ]]; then
    printf '%s\n' "${bad[@]}"
    return 1
  fi
  echo "/ traversable, ${data_dir} ${DB_DIR_MODE}, vpn.db* ${DB_FILE_MODE}, all ${expect_owner}"
  return 0
}

# --------------------------------------------------------------------------- #
# Backup staging — the archive has to be RIGHT AT THE SOURCE
# --------------------------------------------------------------------------- #
# Everything a rollback restores is staged under $STAGE and archived with
# `tar -C "$STAGE" .`, which records the staging root itself as the archive's "./"
# member. `mktemp -d` creates that root 0700 — and a 0700 "./" member is exactly
# what chmod'd / to 0700 during the 2026-07-29 rollback (see the section above).
# Patching the consequence on the extraction side is not enough: an archive is a
# durable artefact that outlives this script and may be unpacked by hand, so the
# archive itself must be harmless. Hence: an explicit 0755 staging root, the data
# dir at the same tight mode it has on the host, and the sqlite snapshot handed to
# the reader user at ${DB_FILE_MODE} BEFORE it is archived.
declare -a manifest=()

# The staging root, created explicitly at 0755 instead of inheriting 0700.
make_stage_dir() {
  local d
  d="$(mktemp -d)" || return 1
  # mktemp -d is 0700 by design — correct for a private temp dir, wrong for a
  # directory that also becomes the archive's "./" member, whose mode a root
  # `tar -x -C /` applies to /. Set it explicitly; never inherit it.
  install -d -m0755 "$d" || return 1
  printf '%s' "$d"
}

stage_path() {
  local p="$1"
  if [[ -e "$p" ]]; then
    install -d -m0755 "${STAGE}$(dirname "$p")"
    cp -a "$p" "${STAGE}${p}"
    manifest+=("${p#/}")
    log "  backed up ${p}"
  else
    log "  (absent, skipped) ${p}"
  fi
}

# sqlite3 runs as root here, so `.backup` lands as root:root 0644 — precisely the
# owner/mode combination the 2026-07-29 restore wrote back onto the live DB. Fix it
# in the STAGING copy so the archive carries the reader user and owner-only mode,
# and a restore (by this script or by hand) reproduces them.
stage_db_snapshot() {
  local dest="${STAGE}${DB_PATH}" staged_dir owner
  staged_dir="${STAGE}$(dirname "$DB_PATH")"
  install -d -m0755 "$staged_dir"
  # Explicit second step: `install -d -m` applies the mode to the leaf only, and
  # the intermediate /opt, /opt/vpn-service members must stay 0755 — an archive
  # carrying 0700 for those would be the same outage one level down.
  chmod "$DB_DIR_MODE" "$staged_dir"
  sqlite3 "$DB_PATH" ".backup '${dest}'"
  owner="$(db_target_owner)"
  # Strict on purpose (no `|| true`): an archive whose DB copy could not be secured
  # is not a backup worth handing to a future rollback. Failing here is safe — the
  # trap is still `interim`, so the bot is restarted and nothing else was touched.
  chown "$owner" "$dest"
  chmod "$DB_FILE_MODE" "$dest"
  manifest+=("${DB_PATH#/}")
  log "  backed up ${DB_PATH} (sqlite .backup snapshot, staged ${owner} ${DB_FILE_MODE})"
}

# The "." operand is the staging root; tar records it as the "./" member with that
# directory's mode, which is why make_stage_dir sets it explicitly.
create_backup_archive() {
  local archive="$1"
  tar --xattrs --acls -czf "$archive" -C "$STAGE" .
}

# --------------------------------------------------------------------------- #
# Backend-unit resolution + UNIT_SET assembly (factored into functions so the
# self-test harness can drive them with stubbed systemctl/awg/ip/stat).
# --------------------------------------------------------------------------- #
# .env value or a default when unset/empty (defaults mirror config/settings.py).
env_or() { local v; v="$(env_val "$1")"; [[ -n "$v" ]] && printf '%s' "$v" || printf '%s' "$2"; }
yesno()  { is_true "$1" && echo yes || echo no; }
proto_add() { PROTO_LABEL+=("$1"); PROTO_GATE+=("$2"); PROTO_ON+=("$3"); PROTO_UNIT+=("$4"); }

# .env values the bot normalises or refuses (config/settings.py), checked in Phase 1
# before anything changes. $1 = the checkout. Needs resolve_backend_units (MTPROTO_ON).
#   MTPROTO_SECRET (static mode): its FORMAT, through the checkout's own classifier
#     (utils/mtproto_secret.py — the secret on stdin, never in argv), printed as a
#     class and never as the value (audit Z04-039). A dd prefix or base64 is
#     normalised by the bot; a value in no known format turns the static links off
#     (the bot starts, the admin panel shows it): a WARNING here, never fatal.
#   SUBSCRIPTION_PUBLIC_PORT == SUBSCRIPTION_BIND_PORT with the subscription on:
#     vpn-bot-subscription refuses to start on it (subscription_server/config.py) —
#     refused here, before a restart of the endpoint could fail.
settings_env_phase1() {
  local root="${1%/}" mode cls pub bind
  if [[ "${MTPROTO_ON:-no}" == "yes" ]]; then
    mode="$(env_val MTPROTO_MODE)"
    if [[ -z "$mode" || "${mode,,}" == "static" ]]; then
      cls="$(env_val MTPROTO_SECRET | python3 -I "${root}/utils/mtproto_secret.py" 2>/dev/null)" || cls=""
      case "$cls" in
        plain|ee) log "MTProto: MTPROTO_SECRET format: ${cls}" ;;
        dd)       log "MTProto: MTPROTO_SECRET format: dd — the bot builds the links from the key without the prefix" ;;
        invalid)  warn "MTProto: MTPROTO_SECRET is in no known format (32 hex digits, dd + 32 hex, ee fake-TLS or their base64): the bot starts with the static MTProto links off and shows it in the proxy panel. Fix ${ENV_FILE} to turn them back on." ;;
        empty)    warn "MTProto: MTPROTO_SECRET is not set while MTPROTO_ENABLED=true in static mode: the bot refuses to start without it." ;;
        *)        warn "MTProto: could not classify MTPROTO_SECRET (python3 ${root}/utils/mtproto_secret.py failed); the bot checks it at start." ;;
      esac
    fi
  fi
  if is_true "$(env_val SUBSCRIPTION_ENABLED)"; then
    pub="$(env_val SUBSCRIPTION_PUBLIC_PORT)"
    bind="$(env_or SUBSCRIPTION_BIND_PORT 8445)"
    if [[ "$pub" =~ ^[0-9]{1,5}$ && "$bind" =~ ^[0-9]{1,5}$ ]] && (( 10#$pub != 0 && 10#$pub == 10#$bind )); then
      phase1_stop env_ports "$ENV_FILE" "${ENV_FILE}: SUBSCRIPTION_PUBLIC_PORT=${pub} is also SUBSCRIPTION_BIND_PORT: vpn-bot-subscription refuses to start on it (its public listener binds every interface, loopback included). Give the public listener another port (or 0 to turn it off) and re-run; nothing was changed."
    fi
  fi
  return 0
}

# MTProxy managed drop-in: directory derived from ${MTPROTO_SERVICE_NAME}; probe
# BOTH the new (vpn-bot-managed.conf) and legacy (vpnbot-managed.conf) spellings.
resolve_mtproxy_dropin() {
  local dir="/etc/systemd/system/${MTPROTO_SERVICE_NAME_V}.service.d"
  MTPROXY_DROPIN_FOUND=""
  if   [[ -f "${dir}/vpn-bot-managed.conf" ]]; then MTPROXY_DROPIN_FOUND="${dir}/vpn-bot-managed.conf"
  elif [[ -f "${dir}/vpnbot-managed.conf"  ]]; then MTPROXY_DROPIN_FOUND="${dir}/vpnbot-managed.conf"; fi
}

# --------------------------------------------------------------------------- #
# The account the MTProto proxy runs as (cross-zone Z04/Z08)
# --------------------------------------------------------------------------- #
# deploy/run-mtproxy-managed starts mtproto-proxy as root with `-u <account>`: the
# proxy binds its port (443 included) as root, then drops to the account, so no
# CAP_NET_BIND_SERVICE is needed. The account is never root: MTPROTO_RUN_USER empty,
# "root", "0" or a uid-0 alias means the dedicated system account (the same rule as
# config/settings.py _mtproto_run_account and the wrapper's resolve_run_user). The
# deploy creates that account where MTProxy is enabled and it is missing — like the
# installer creates vpn-bot and hysteria — and the rollback removes what it created.
MTPROXY_DEFAULT_RUN_USER="mtproxy"
MTPROXY_RUN_USER_V=""        # the account mtproxy will run as (Phase 1)
MTPROXY_RUN_USER_NOTE=""     # why, when it is not .env's MTPROTO_RUN_USER verbatim
MTPROXY_USER_CREATE=0        # Phase 1: the dedicated account is missing and is needed
MTPROXY_USER_CREATED=0       # Phase 2 created it (the rollback removes it)

mtproxy_account_is_root() {
  local a="$1"
  [[ -z "$a" || "$a" == "root" || "$a" =~ ^0+$ ]] && return 0
  [[ "$(id -u "$a" 2>/dev/null)" == "0" ]]
}

# Phase 1 (read-only): MTPROXY_RUN_USER_V / _NOTE / MTPROXY_USER_CREATE.
mtproxy_run_user_plan() {
  local raw
  MTPROXY_RUN_USER_V=""; MTPROXY_RUN_USER_NOTE=""; MTPROXY_USER_CREATE=0
  [[ "${MTPROTO_ON:-no}" == "yes" ]] || return 0
  raw="$(env_val MTPROTO_RUN_USER)"
  raw="${raw:-$MTPROXY_DEFAULT_RUN_USER}"
  if mtproxy_account_is_root "$raw"; then
    MTPROXY_RUN_USER_V="$MTPROXY_DEFAULT_RUN_USER"
    MTPROXY_RUN_USER_NOTE="MTPROTO_RUN_USER='${raw}' names root — the bot and the wrapper use '${MTPROXY_DEFAULT_RUN_USER}' instead"
  else
    MTPROXY_RUN_USER_V="$raw"
  fi
  if [[ "$MTPROXY_RUN_USER_V" == "$MTPROXY_DEFAULT_RUN_USER" ]] && ! id -u "$MTPROXY_DEFAULT_RUN_USER" >/dev/null 2>&1; then
    MTPROXY_USER_CREATE=1
  fi
  return 0
}

mtproxy_run_user_report_line() {
  if [[ "${MTPROTO_ON:-no}" != "yes" ]]; then printf 'mtproxy run user  : n/a (MTProxy not enabled here)'; return 0; fi
  printf 'mtproxy run user  : %s' "$MTPROXY_RUN_USER_V"
  (( MTPROXY_USER_CREATE )) && printf ' (system account missing — Phase 2 creates it)'
  [[ -n "$MTPROXY_RUN_USER_NOTE" ]] && printf '; %s' "$MTPROXY_RUN_USER_NOTE"
  return 0
}

# Phase 2 (armed): create the dedicated account when Phase 1 found it missing.
# Idempotent: re-checks before the mutation; a failure rolls back.
ensure_mtproxy_run_user() {
  (( MTPROXY_USER_CREATE )) || return 0
  if id -u "$MTPROXY_DEFAULT_RUN_USER" >/dev/null 2>&1; then return 0; fi
  log "creating the system account '${MTPROXY_DEFAULT_RUN_USER}' the MTProto proxy runs as"
  useradd --system --user-group --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin "$MTPROXY_DEFAULT_RUN_USER" \
    || rollback_now "useradd ${MTPROXY_DEFAULT_RUN_USER} failed"
  MTPROXY_USER_CREATED=1
}

# Rollback: remove the account this deploy created (nothing runs as it yet — the
# proxy picks it up on its next start, which a rolled-back deploy never reaches).
mtproxy_run_user_rollback() {
  (( MTPROXY_USER_CREATED )) || return 0
  if pgrep -u "$MTPROXY_DEFAULT_RUN_USER" >/dev/null 2>&1; then
    echo "account ${MTPROXY_DEFAULT_RUN_USER} created by this deploy is in use — kept"
    return 0
  fi
  userdel "$MTPROXY_DEFAULT_RUN_USER" >/dev/null 2>&1
  echo "removed the account ${MTPROXY_DEFAULT_RUN_USER} this deploy created: rc=$?"
}

# Backend unit names + which protocols are enabled come from .env (the single
# source of truth on the host); protocols are MODULAR, toggled at runtime, so a
# missing backend unit is NORMAL, not a config error. Populates *_V / *_ON /
# PROTO_* and points XRAY_UNIT (rollback's restart target) at the .env name.
resolve_backend_units() {
  XRAY_SERVICE_NAME_V="$(env_or XRAY_SERVICE_NAME xray)"
  SOCKS5_SERVICE_NAME_V="$(env_or SOCKS5_SERVICE_NAME danted)"
  MTPROTO_SERVICE_NAME_V="$(env_or MTPROTO_SERVICE_NAME mtproxy)"
  HY2_SERVICE_NAME_V="$(env_or HYSTERIA2_SERVICE_NAME hysteria-server)"
  HY2_AUTH_SERVICE_NAME_V="$(env_or HYSTERIA2_AUTH_SERVICE_NAME "$HY2_AUTH_DEFAULT_NAME")"
  AWG_IFACE_V="$(env_or AWG_INTERFACE awg0)"
  SOCKS5_ON="$(yesno "$(env_val SOCKS5_ENABLED)")"
  MTPROTO_ON="$(yesno "$(env_val MTPROTO_ENABLED)")"
  HYSTERIA2_ON="$(yesno "$(env_val HYSTERIA2_ENABLED)")"
  # Not a protocol (no uninstall marker, not in PROTO_*): only the MANAGED_HOST_FILES
  # gate of the subscription endpoint's unit (gate=SUBSCRIPTION).
  # Read by mh_gate_open through ${gate}_ON (gate=SUBSCRIPTION), not by name.
  # shellcheck disable=SC2034
  SUBSCRIPTION_ON="$(yesno "$(env_val SUBSCRIPTION_ENABLED)")"
  # Removed from the host (uninstall marker): off, whatever .env says. Xray has no
  # *_ENABLED flag at all, so the marker is its only "off".
  XRAY_ON="yes"
  if proto_uninstalled xray;      then XRAY_ON="no"; fi
  if proto_uninstalled socks5;    then SOCKS5_ON="no"; fi
  if proto_uninstalled mtproto;   then MTPROTO_ON="no"; fi
  if proto_uninstalled hysteria2; then HYSTERIA2_ON="no"; fi
  XRAY_UNIT="${XRAY_SERVICE_NAME_V}.service"
  # Modular-protocol matrix (label | gate var | gate on | unit). Reset first so
  # repeated calls (tests) do not accumulate.
  PROTO_LABEL=(); PROTO_GATE=(); PROTO_ON=(); PROTO_UNIT=()
  proto_add "Xray"           "always"            "$XRAY_ON"      "${XRAY_SERVICE_NAME_V}.service"
  proto_add "SOCKS5"         "SOCKS5_ENABLED"    "$SOCKS5_ON"    "${SOCKS5_SERVICE_NAME_V}.service"
  proto_add "MTProto"        "MTPROTO_ENABLED"   "$MTPROTO_ON"   "${MTPROTO_SERVICE_NAME_V}.service"
  proto_add "Hysteria2"      "HYSTERIA2_ENABLED" "$HYSTERIA2_ON" "${HY2_SERVICE_NAME_V}.service"
  proto_add "Hysteria2-auth" "HYSTERIA2_ENABLED" "$HYSTERIA2_ON" "${HY2_AUTH_SERVICE_NAME_V}.service"
  resolve_mtproxy_dropin
}

# Assemble the watched UNIT_SET as the de-duplicated union of, in order:
#   (a) backend units DERIVED FROM .env (only enabled protocols),
#   (b) the data-plane units in $WT/deploy/managed-units.list (no .env var),
#   (c) the basenames of every shipped deploy/*.service (excluding *.example),
# then snapshot each installed unit's class + pre-state (active/enabled).
assemble_unit_set() {
  local raw line f base u utype urae tmr t
  UNIT_SET=(); MANAGED_LIST=(); UNINSTALLED_UNITS=()
  # Xray: always expected — unless removed from the host (it has no .env gate). A
  # removed protocol's units are added here too, only so the filter below moves them
  # into UNINSTALLED_UNITS and the report can name them.
  UNIT_SET+=("${XRAY_SERVICE_NAME_V}.service")
  if [[ "$SOCKS5_ON"    == "yes" ]] || proto_uninstalled socks5;  then UNIT_SET+=("${SOCKS5_SERVICE_NAME_V}.service"); fi
  if [[ "$MTPROTO_ON"   == "yes" ]] || proto_uninstalled mtproto; then UNIT_SET+=("${MTPROTO_SERVICE_NAME_V}.service"); fi
  if [[ "$HYSTERIA2_ON" == "yes" ]] || proto_uninstalled hysteria2; then
    UNIT_SET+=("${HY2_SERVICE_NAME_V}.service")
    UNIT_SET+=("${HY2_AUTH_SERVICE_NAME_V}.service")
  fi
  while IFS= read -r raw; do
    line="${raw%%#*}"; line="$(printf '%s' "$line" | xargs)"
    [[ -n "$line" ]] && { UNIT_SET+=("$line"); MANAGED_LIST+=("$line"); }
  done < "$WT/deploy/managed-units.list"
  shopt -s nullglob
  for f in "$WT"/deploy/*.service; do
    base="$(basename "$f")"; [[ "$base" == *.example.service ]] && continue
    # The hy2-auth repo file runs here under the .env name (hy2_auth_unit_phase1).
    [[ "$base" == "${HY2_AUTH_UNIT_SRC##*/}" ]] && base="${HY2_AUTH_SERVICE_NAME_V:-$HY2_AUTH_DEFAULT_NAME}.service"
    UNIT_SET+=("$base")
  done
  shopt -u nullglob
  readarray -t UNIT_SET < <(printf '%s\n' "${UNIT_SET[@]}" | awk 'NF && !seen[$0]++')
  # Units of a protocol removed from the host leave the watched set: they are gone
  # (or masked, awg-quick@awg0) on purpose, which is neither a regression nor drift.
  local owner
  local -a watched=()
  for u in "${UNIT_SET[@]}"; do
    owner="$(unit_uninstalled_owner "$u")"
    if [[ -n "$owner" ]]; then UNINSTALLED_UNITS+=("${u}|${owner}"); else watched+=("$u"); fi
  done
  UNIT_SET=("${watched[@]}")

  skipped=()
  for u in "${UNIT_SET[@]}"; do
    [[ "$u" == "$BOT_UNIT" ]] && continue   # vpn-bot is checked absolutely, later
    if ! unit_exists "$u"; then skipped+=("$u"); continue; fi
    utype="$(systemctl show -p Type --value "$u" 2>/dev/null)"
    urae="$(systemctl show -p RemainAfterExit --value "$u" 2>/dev/null)"
    if [[ "$utype" == "oneshot" && "$urae" == "yes" ]]; then
      U_CLASS[$u]="state-only"; U_TARGET[$u]="$u"
    elif [[ "$utype" == "oneshot" ]]; then
      tmr="${u%.service}.timer"
      if unit_exists "$tmr"; then U_CLASS[$u]="timer"; U_TARGET[$u]="$tmr"
      else U_CLASS[$u]="oneshot-no-timer"; U_TARGET[$u]="$u"; fi
    else
      U_CLASS[$u]="regular"; U_TARGET[$u]="$u"
    fi
    t="${U_TARGET[$u]}"
    U_PRE_ACTIVE[$u]="$(systemctl is-active "$t" 2>/dev/null || true)"
    U_PRE_ENABLED[$u]="$(systemctl is-enabled "$t" 2>/dev/null || true)"
  done
}

# Classify one modular-protocol backend for the report. A disabled protocol whose
# unit is absent is NORMAL (INFO); only *enabled but not loaded* is a real
# breakage (WARN). Args: label gate on unit. Echoes a single status phrase.
classify_proto() {
  local gate="$2" on="$3" unit="$4" owner
  owner="$(unit_uninstalled_owner "$unit")"
  if [[ -n "$owner" ]]; then
    echo "INFO: removed from this host (${UNINSTALL_MARKER_DIR}/${owner}) — not watched"; return 0
  fi
  if unit_exists "$unit"; then
    echo "OK"
  elif [[ "$gate" == "always" ]]; then
    echo "WARN: expected backend not loaded"
  elif [[ "$on" == "yes" ]]; then
    echo "WARN: ${gate}=true but unit not loaded (real breakage)"
  else
    echo "INFO: protocol not deployed (${gate}=false)"
  fi
}

# Reverse guard: running services (vpn/xray/awg/warp/hy2/proxy) that are NOT in
# UNIT_SET — the real detector of a rename or a config gap. Prints one per line.
running_not_watched() {
  local -A inset=() selfdiag=()
  local x svc running
  for x in "${UNIT_SET[@]}"; do inset["$x"]=1; done
  # Key the self-diagnostic allowlist by its suffix-stripped name so an override
  # that adds or omits the `.service` suffix on DEPLOY_UNIT still matches (see the
  # DEPLOY_SELF_UNITS comment near its declaration).
  for x in "${DEPLOY_SELF_UNITS[@]}"; do selfdiag["${x%.service}"]=1; done
  running="$(systemctl list-units --type=service --state=running --no-legend 2>/dev/null \
             | awk '{for(i=1;i<=NF;i++) if($i ~ /\.service$/){print $i; break}}' || true)"
  while IFS= read -r svc; do
    [[ -n "$svc" ]] || continue
    # The producer is `printf '%s'` of a SINGLE service token (no newline), so it
    # finishes writing before grep -q can exit — the upstream cannot take SIGPIPE.
    # sigpipe-safe: single-token producer completes before the consumer can exit.
    printf '%s' "$svc" | grep -qiE 'vpn|xray|awg|hy2|hyster|warp|mtpro|dante|socks' || continue
    [[ -n "${inset[$svc]:-}" ]] && continue
    # The deploy executor's own transient carrier unit is NOT a watched service:
    # exclude it from this detector only, never from UNIT_SET or any drift check.
    [[ -n "${selfdiag[${svc%.service}]:-}" ]] && continue
    # shellcheck disable=SC2053  # the right-hand side IS the glob
    [[ "${svc%.service}" == ${DEPLOY_SELF_UNIT_GLOB} ]] && continue
    printf '%s\n' "$svc"
  done <<< "$running"
}

# --------------------------------------------------------------------------- #
# Test-venv freshness stamp
# --------------------------------------------------------------------------- #
# Digest of the CONTENT of both constraints files in the given tree. Phase 1
# compares it against ${TEST_VENV}/.constraints-stamp to decide whether the
# cached test venv still matches the tree under test.
#
# INVARIANT: the stamp depends on the file CONTENT and on NOTHING else — above
# all not on where the files live.
#
# WHY `cat FILE... | sha256sum` and never `sha256sum FILE... | sha256sum`:
# `sha256sum FILE1 FILE2` prints "<hash>␠␠<path>" per file, so its output
# CONTAINS the paths, and hashing that text hashes the paths too. The files are
# read from $WT — a detached worktree created under a FRESH `mktemp -d` on every
# run (/tmp/tmp.XXXXXXXXXX/...). Hashing that output therefore produced a
# different stamp on every deploy even for byte-identical constraints: it never
# matched the recorded stamp, the venv was wiped and rebuilt from scratch each
# time, and the "reusing test venv" branch below was dead code. Do not
# "simplify" this back into hashing `sha256sum`'s output.
# (Kept above the DEPLOY_SELFTEST seam so the stamp tests can drive it.)
constraints_stamp() {
  local wt="$1" f
  # A missing or unreadable file would make `cat` contribute nothing for it and
  # still yield a well-formed stamp — silently one that ignores half the pins.
  # Fail loudly instead; a wrong stamp means testing against the wrong deps.
  for f in "$wt/constraints-hashed.txt" "$wt/constraints-dev-hashed.txt"; do
    [[ -r "$f" ]] || STOP="repo_file ${f#"$wt"/}" die "constraints file not readable: ${f} — cannot compute the test venv stamp"
  done
  cat "$wt/constraints-hashed.txt" "$wt/constraints-dev-hashed.txt" | sha256sum | awk '{print $1}'
}

# --------------------------------------------------------------------------- #
# The live tree's branch — always local `main` (the main server)
# --------------------------------------------------------------------------- #
# Phase 2 used to advance the tree with `git reset --hard origin/main`, which moves
# WHATEVER branch is checked out. The production checkout had been left on a feature
# branch (feat/offsite-system-bundle), so every deploy rewrote that branch to the tip
# of main and `git status` named a branch the host was not running. The live tree is
# now always on local `main`, created or reset to the commit it must carry:
#   Phase 2                  git checkout -f -B main <DEPLOY_SHA> (origin/main as fetched,
#                            the commit Phase 1 tested)
#   rollback                 git checkout -f -B main PREV_SHA   (restore_tree_to)
#   no-op guard              git checkout -B main origin/main   (HEAD is already that
#                            commit: no file changes, no -f so a local edit stays, the
#                            bot is not restarted — noop_pin_branch)
# `checkout -f -B` is `reset --hard` onto main: local changes to tracked files are
# discarded (fetch_origin_main has refused a dirty tree before Phase 2 anyway),
# untracked files stay. The branch the tree was on is never deleted or moved again.
# A RELAY does not use any of this: it deploys a release, detached (the relay block
# below — relay_resolve_target, pin_tree_detached, restore_tree_detached).
DEPLOY_BRANCH="main"
# The revision Phase 1 tests (run_checkout_tests) and its name in the log. On the main
# server fetch_origin_main sets DEPLOY_TARGET to DEPLOY_SHA, the commit origin/main
# pointed at right after the fetch; a relay sets both in relay_resolve_target.
# DEPLOY_SHA, never the moving ref, is what Phase 2 checks out: origin/main moves with
# ANY later `git fetch origin main` in this checkout — the wizard's «plan», a CHECK=1
# redeploy.sh (it fetches before it can see this run's lock) — and the whole of
# Phase 1 used to be a window in which Phase 2 would deploy a commit nobody tested.
DEPLOY_TARGET="origin/main"
DEPLOY_TARGET_LABEL="origin/main"
DEPLOY_SHA=""
BRANCH_BEFORE=""     # the branch Phase 1 found (empty = detached HEAD)
BRANCH_BLOCKER=""    # another worktree that has DEPLOY_BRANCH checked out (branch_blocker)

# The checked-out branch, or nothing on a detached HEAD.
current_branch() { git symbolic-ref -q --short HEAD 2>/dev/null || true; }

# "branch <name>" / "a detached HEAD", for messages.
branch_text() { if [[ -n "$1" ]]; then printf 'branch %s' "$1"; else printf 'a detached HEAD'; fi; }

# The path of ANOTHER worktree that has DEPLOY_BRANCH checked out; nothing when none.
# While one does, `checkout -B main` here is wrong on every git: git >= 2.45 refuses it
# (Phase 2 would fail into a rollback), older git moves `main` under that worktree's
# feet and leaves two trees on one branch. Phase 1 stops on it instead.
branch_blocker() {
  local here line wt=""
  here="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  [[ -n "$here" ]] || here="$PWD"
  here="$(realpath -m "$here" 2>/dev/null || printf '%s' "$here")"
  while IFS= read -r line; do
    case "$line" in
      "worktree "*) wt="${line#worktree }" ;;
      "branch refs/heads/${DEPLOY_BRANCH}")
        if [[ -n "$wt" && "$(realpath -m "$wt" 2>/dev/null || printf '%s' "$wt")" != "$here" ]]; then
          printf '%s' "$wt"; return 0
        fi ;;
    esac
  done < <(git worktree list --porcelain 2>/dev/null)
  return 0
}

# Phase 1 (fetch_origin_main, the main server): record where the tree is and WARN when
# that is not local DEPLOY_BRANCH. Read-only.
deploy_branch_phase1() {
  BRANCH_BEFORE="$(current_branch)"
  BRANCH_BLOCKER="$(branch_blocker)"
  if [[ "$BRANCH_BEFORE" != "$DEPLOY_BRANCH" ]]; then
    warn "the live checkout is on $(branch_text "$BRANCH_BEFORE"), not on local ${DEPLOY_BRANCH} — the deploy moves it to ${DEPLOY_BRANCH} (git checkout -B ${DEPLOY_BRANCH} origin/main)$([[ -n "$BRANCH_BEFORE" ]] && printf '; branch %s itself is left where it is' "$BRANCH_BEFORE")"
  fi
  if [[ -n "$BRANCH_BLOCKER" ]]; then
    warn "local ${DEPLOY_BRANCH} is checked out in another worktree (${BRANCH_BLOCKER}) — the deploy cannot put the live tree on it; remove that worktree (git worktree remove ${BRANCH_BLOCKER})"
  fi
  return 0
}

# One report line (the main server's PHASE1_ONLY report).
branch_report_line() {
  if [[ "$BRANCH_BEFORE" == "$DEPLOY_BRANCH" ]]; then
    printf 'branch            : %s (the deploy keeps the tree on it)' "$DEPLOY_BRANCH"
  else
    printf 'branch            : WARN %s — the deploy moves the tree to local %s (git checkout -B %s origin/main)' \
      "$(branch_text "$BRANCH_BEFORE")" "$DEPLOY_BRANCH" "$DEPLOY_BRANCH"
  fi
  if [[ -n "$BRANCH_BLOCKER" ]]; then
    printf ' — BLOCKED: %s is checked out in %s, a real deploy stops' "$DEPLOY_BRANCH" "$BRANCH_BLOCKER"
  fi
}

# Phase 2 (the main server): the live tree to <rev> on local DEPLOY_BRANCH, reset --hard style.
pin_tree_to_main() { git checkout --quiet --force -B "$DEPLOY_BRANCH" "$1"; }

# The production venv, from the tree just checked out (cwd = APP_DIR): the SAME
# hash-pinned install as install.sh's build_venv and Phase 1's test venv — every
# artifact pip fetches is checked against constraints-hashed.txt, so a wheel swapped
# on the index (or on the way) cannot land in the venv the root bot runs from. It used
# to be `pip install -r requirements.txt -c constraints.txt`: versions pinned, bytes
# not. A tree from before that file existed (a version rollback to a commit older
# than 2026-11-15) falls back to that form, with a WARN.
install_prod_deps() {
  if [[ -f constraints-hashed.txt ]]; then
    "${VENV}/bin/pip" install --require-hashes -r constraints-hashed.txt
  else
    warn "this tree has no constraints-hashed.txt — prod dependencies installed WITHOUT hash checks (requirements.txt + constraints.txt)"
    "${VENV}/bin/pip" install -r requirements.txt -c constraints.txt
  fi
}

# Rollback (the main server): the tree back to <sha> on local DEPLOY_BRANCH. Should git refuse
# the branch (a stale refs/heads/main.lock, main taken by another worktree on git >=
# 2.45), the CODE still comes back: a forced DETACHED checkout of <sha>, which writes no
# branch ref at all — PREV_SHA matters more than the branch's name, and the next
# deploy's Phase 1 WARNs about the detached HEAD. Prints the report line; never fails.
restore_tree_to() {
  local sha="$1" rc rc2
  git checkout --quiet --force -B "$DEPLOY_BRANCH" "$sha" >/dev/null 2>&1 && rc=0 || rc=$?
  if (( rc == 0 )); then
    printf 'git checkout -f -B %s %s: rc=0' "$DEPLOY_BRANCH" "$sha"
    return 0
  fi
  git checkout --quiet --force --detach "$sha" >/dev/null 2>&1 && rc2=0 || rc2=$?
  printf 'git checkout -f -B %s %s: rc=%s — FELL BACK to git checkout -f --detach %s: rc=%s%s' \
    "$DEPLOY_BRANCH" "$sha" "$rc" "$sha" "$rc2" \
    "$( ((rc2 == 0)) && printf ' (code restored, HEAD detached)' || printf ' — CODE NOT RESTORED — MANUAL ACTION REQUIRED')"
  return 0
}

# The no-op guard (HEAD == origin/main, no FORCE): normalize the branch only. HEAD is
# already the commit `main` gets, so the checkout changes no file and, without -f,
# carries any local edit over untouched; nothing is stopped or restarted.
noop_pin_branch() {
  [[ "$BRANCH_BEFORE" == "$DEPLOY_BRANCH" ]] && return 0
  if [[ -n "$BRANCH_BLOCKER" ]]; then
    warn "left on $(branch_text "$BRANCH_BEFORE"): local ${DEPLOY_BRANCH} is checked out in ${BRANCH_BLOCKER}"
    return 0
  fi
  if git checkout --quiet -B "$DEPLOY_BRANCH" "${DEPLOY_SHA:-origin/main}"; then
    log "moved the checkout from $(branch_text "$BRANCH_BEFORE") to local ${DEPLOY_BRANCH} at origin/main (${TAG}) — the same commit: no file changed, vpn-bot not restarted"
  else
    warn "could not move the checkout to local ${DEPLOY_BRANCH} (git checkout -B ${DEPLOY_BRANCH} origin/main failed) — left on $(branch_text "$BRANCH_BEFORE"); nothing else changed"
  fi
  return 0
}

# --------------------------------------------------------------------------- #
# Merged local branches — removed after a successful deploy (both roles)
# --------------------------------------------------------------------------- #
# A checkout that once followed feature branches keeps every one of them (the main
# server had 15 on 2026-11-16). Once a deploy is certain — after disarm, so this can
# never roll a deploy back — every local branch whose tip is an ANCESTOR OF
# origin/main is deleted, except the branch the tree is on and DEPLOY_BRANCH.
#
# Candidates: `git for-each-ref --merged origin/main refs/heads/`, branches only, each
# with the sha it pointed at when listed. Not `git branch --merged`: on a detached HEAD
# (a relay, always) it also prints the pseudo-line "(HEAD detached at <sha>)", which
# was then fed to the deletion — a WARN on every relay deploy.
#
# The rule: the listed sha is an ancestor of origin/main, re-checked right before the
# deletion (`git merge-base --is-ancestor <sha> origin/main`), and the deletion is
# `git update-ref -d refs/heads/<b> <sha>` — WITH the old value, so git refuses when
# the branch has moved since it was listed: what goes is exactly a commit origin/main
# contains. Then `git config --remove-section branch.<b>` (no section is fine). A
# branch that is not an ancestor of origin/main is never touched; NEVER -D.
#
# Why not `git branch -d`: it checks a branch against its UPSTREAM when it has one,
# not against origin/main. The deploy fetches only main, so origin/<b> is a stale
# remote-tracking ref, and a local branch that an old deploy moved with reset --hard
# is "ahead" of it (up to 149 commits). On 2026-11-16 that refused 10 of 13 merged
# branches on the main server: "not deleting branch '<b>' that is not yet merged to
# 'refs/remotes/origin/<b>', even though it is merged to HEAD".
#
# update-ref, unlike branch -d, has none of git's "branch in use" checks, so they are
# done here (merged_branches_held): a branch another worktree has checked out, or
# one a rebase or bisect in any worktree is working on (the worktree then shows as
# detached), is kept — deleting it would leave that worktree on a missing branch or
# break `git rebase --continue`. A SYMBOLIC branch ref is kept too: update-ref
# follows it and would delete its target (refs/heads/alias -> main would take main);
# --no-deref covers one that turns symbolic after the listing. Every refusal is a
# warning, never a failure. Every deletion is logged with the commit it pointed at
# ("Deleted branch X (was <sha>)"), so a branch comes back with `git branch X <sha>`.
# DEPLOY OK carries one counter line.
MERGED_DELETED=0
MERGED_KEPT=0
delete_merged_branches() {
  local current line ref sha symref b out rc
  local -A held=()
  MERGED_DELETED=0; MERGED_KEPT=0
  current="$(current_branch)"
  while IFS= read -r line; do
    held["${line%%$'\t'*}"]="${line#*$'\t'}"
  done < <(merged_branches_held)
  while IFS=' ' read -r ref sha symref; do
    [[ "$ref" == refs/heads/?* && -n "$sha" ]] || continue
    b="${ref#refs/heads/}"
    [[ "$b" != "$current" && "$b" != "$DEPLOY_BRANCH" ]] || continue
    if [[ -n "$symref" ]]; then
      MERGED_KEPT=$(( MERGED_KEPT + 1 ))
      warn "merged branch ${b} kept — a symbolic ref to ${symref}, never deleted (update-ref would take ${symref})"
      continue
    fi
    if [[ -n "${held[$ref]+x}" ]]; then
      MERGED_KEPT=$(( MERGED_KEPT + 1 ))
      warn "merged branch ${b} kept — ${held[$ref]}"
      continue
    fi
    rc=0; git merge-base --is-ancestor "$sha" origin/main >/dev/null 2>&1 || rc=$?
    if (( rc != 0 )); then
      MERGED_KEPT=$(( MERGED_KEPT + 1 ))
      warn "merged branch ${b} kept — ${sha} is not an ancestor of origin/main (git merge-base --is-ancestor: rc=${rc})"
      continue
    fi
    if ! out="$(git update-ref --no-deref -d "$ref" "$sha" 2>&1)"; then
      MERGED_KEPT=$(( MERGED_KEPT + 1 ))
      warn "merged branch ${b} kept — git update-ref --no-deref -d ${ref} ${sha} refused: ${out//$'\n'/; }"
      continue
    fi
    if ! git config --remove-section "branch.${b}" >/dev/null 2>&1 && branch_config_left "$b"; then
      warn "merged branch ${b}: its config section is left (git config --remove-section branch.${b} failed) — harmless, remove it by hand"
    fi
    MERGED_DELETED=$(( MERGED_DELETED + 1 ))
    log "merged branch: Deleted branch ${b} (was ${sha})."
  done < <(git for-each-ref --format='%(refname) %(objectname) %(symref)' --merged origin/main refs/heads/ 2>/dev/null || true)
  return 0
}

# The branches git itself treats as in use, one "<refs/heads/X><TAB><why>" per line (a
# tab never occurs in a refname, "|" may): the branch each OTHER worktree has checked
# out (this one's is `current`, excluded anyway), and the branch a rebase
# (rebase-merge/ or rebase-apply/head-name) or a bisect (BISECT_START) is working on
# in any worktree, this one included. Those worktrees are detached while it runs, so
# the porcelain listing alone misses them.
merged_branches_held() {
  local line wt="" here common gd f name
  here="$(git rev-parse --show-toplevel 2>/dev/null || true)"
  here="$(realpath -m "${here:-$PWD}" 2>/dev/null || printf '%s' "${here:-$PWD}")"
  while IFS= read -r line; do
    case "$line" in
      "worktree "*) wt="${line#worktree }" ;;
      "branch refs/heads/"*)
        if [[ "$(realpath -m "$wt" 2>/dev/null || printf '%s' "$wt")" != "$here" ]]; then
          printf '%s\tchecked out in another worktree (%s)\n' "${line#branch }" "$wt"
        fi ;;
    esac
  done < <(git worktree list --porcelain 2>/dev/null || true)
  common="$(git rev-parse --git-common-dir 2>/dev/null || true)"
  [[ -n "$common" ]] || return 0
  for gd in "$common" "$common"/worktrees/*; do
    [[ -d "$gd" ]] || continue
    for f in rebase-merge/head-name rebase-apply/head-name; do
      name=""
      [[ -r "${gd}/${f}" ]] && { IFS= read -r name < "${gd}/${f}" || true; }
      if [[ "$name" == refs/heads/?* ]]; then
        printf '%s\tbeing rebased (%s)\n' "$name" "${gd}/${f%%/*}"
      fi
    done
    name=""
    [[ -r "${gd}/BISECT_START" ]] && { IFS= read -r name < "${gd}/BISECT_START" || true; }
    if [[ -n "$name" ]]; then
      printf 'refs/heads/%s\tbeing bisected (%s)\n' "${name#refs/heads/}" "${gd}/BISECT_START"
    fi
  done
  return 0
}

# Does the repo config still hold a key of section [branch "<b>"]? Exact subsection
# match, no regex built from the name ("feat" is not "feat.x"); locale-proof, unlike
# reading git's "no such section" message.
branch_config_left() {
  local n
  while IFS= read -r n; do
    n="${n#branch.}"
    [[ "${n%.*}" == "$1" ]] && return 0
  done < <(git config --local --name-only --get-regexp '^branch\.' 2>/dev/null || true)
  return 1
}

# The DEPLOY OK counter line.
merged_branches_summary() {
  if (( MERGED_DELETED + MERGED_KEPT == 0 )); then
    printf 'none merged into origin/main besides %s' "$DEPLOY_BRANCH"
  else
    printf '%s deleted (ancestors of origin/main; each with its sha in the log above), %s kept (see the WARN lines)' \
      "$MERGED_DELETED" "$MERGED_KEPT"
  fi
}

# The reason of a failed git fetch whose output is $1: what THE network check says (dns /
# egress, without touching its kept history), else dns on git's own «Could not resolve
# host», else fetch.
deploy_fetch_reason() {
  local helper="$DEPLOY_NETCHECK" rc=0
  if [[ -z "$helper" ]]; then
    if [[ -f /usr/local/sbin/vpn-relay-netcheck ]]; then helper=/usr/local/sbin/vpn-relay-netcheck
    elif [[ -f "$APP_DIR/scripts/vpn-relay-netcheck" ]]; then helper="$APP_DIR/scripts/vpn-relay-netcheck"; fi
  fi
  if [[ -n "$helper" && -f "$helper" ]]; then
    timeout 30 python3 -I "$helper" check --no-state >/dev/null 2>&1 || rc=$?
    case "$rc" in
      3) printf 'dns'; return 0 ;;
      4) printf 'egress'; return 0 ;;
    esac
  fi
  if grep -q "Could not resolve host" "$1"; then printf 'dns'; else printf 'fetch'; fi
}

# git fetch "$@" in the current directory, tried again on a network error (the knobs above).
# git's output streams to stderr (the deploy log) as git prints it; deploy.sh keeps only its
# last DEPLOY_FETCH_TAIL_BYTES — in a temporary file, never the whole output in memory —
# to tell a network error from another failure. On a failure DEPLOY_FAIL_REASON says why
# (deploy_fetch_reason) and the exit code is git's.
DEPLOY_FETCH_TAIL_BYTES=8192
deploy_git_fetch() {
  local attempt=1 rc=0 tail
  tail="$(mktemp "${TMPDIR:-/tmp}/vpn-bot-fetch.XXXXXX")" || { DEPLOY_FAIL_REASON=fetch; return 1; }
  while :; do
    # tee hands every line to cat, which writes to OUR stderr (a pipe tee can open — not
    # /dev/stderr, which under systemd is the journal's socket); tail keeps the end only.
    # rc: git's own (PIPESTATUS of the condition, under pipefail).
    if git fetch "$@" 2>&1 | tee >(cat >&2) | tail -c "$DEPLOY_FETCH_TAIL_BYTES" > "$tail"; then
      rc=0
    else
      rc="${PIPESTATUS[0]}"
    fi
    if (( rc == 0 )); then rm -f -- "$tail"; return 0; fi
    if (( attempt >= DEPLOY_FETCH_TRIES )) || ! grep -Eqi "$DEPLOY_FETCH_NETWORK_RE" "$tail"; then
      break
    fi
    warn "git fetch failed on a network error (try ${attempt}/${DEPLOY_FETCH_TRIES}) — again in $(( DEPLOY_FETCH_PAUSE * attempt ))s"
    sleep "$(( DEPLOY_FETCH_PAUSE * attempt ))"
    attempt=$(( attempt + 1 ))
  done
  DEPLOY_FAIL_REASON="$(deploy_fetch_reason "$tail")"
  rm -f -- "$tail"
  return "$rc"
}

# Fetch origin/main, set TAG, apply the up-to-date gate (exit 0 unless FORCE /
# PHASE1_ONLY; the no-op still puts the tree on local main) and refuse a dirty working
# tree. The main server's; the main path calls it exactly where this code used to
# stand inline (a relay fetches its target in relay_fetch_target).
fetch_origin_main() {
  log "fetching origin/main"
  deploy_git_fetch origin main || die "git fetch origin main failed (above) — nothing was changed"
  # Resolved ONCE: Phase 1 tests this commit and Phase 2 deploys it (DEPLOY_SHA above).
  DEPLOY_SHA="$(git rev-parse --verify --quiet 'origin/main^{commit}')" \
    || { DEPLOY_FAIL_REASON=fetch; die "git fetch origin main failed to leave a commit in origin/main — nothing was changed"; }
  DEPLOY_TARGET="$DEPLOY_SHA"
  TAG="$(git rev-parse --short "$DEPLOY_SHA")"
  deploy_branch_phase1

  if [[ "$(git rev-parse HEAD)" == "$DEPLOY_SHA" ]]; then
    if [[ "$PHASE1_ONLY" == "1" ]]; then
      log "HEAD already at origin/main (${TAG}); PHASE1_ONLY=1: running Phase 1 checks anyway (no deploy)."
    elif [[ "$FORCE" != "1" ]]; then
      log "HEAD already at origin/main (${TAG}); nothing to deploy. Set FORCE=1 to redeploy anyway."
      noop_pin_branch
      deploy_result_ok noop
      exit 0
    else
      warn "FORCE=1: redeploying although HEAD already equals origin/main"
    fi
  fi

  # Preconditions -------------------------------------------------------------
  refuse_dirty_tree
  # Phase 2 checks the tree out as local main, which is wrong while another worktree has
  # main (branch_blocker). A real deploy stops here, before any mutation; PHASE1_ONLY
  # reports it.
  if [[ -n "$BRANCH_BLOCKER" ]]; then
    phase1_stop branch_held "$BRANCH_BLOCKER" "local ${DEPLOY_BRANCH} is checked out in another worktree (${BRANCH_BLOCKER}) — Phase 2 could not put the live tree on it; remove that worktree first"
  fi
}

# A deploy never discards local changes to tracked files: Phase 2's checkout would
# (it is forced). Both roles, before any mutation.
refuse_dirty_tree() {
  local dirty n
  dirty="$(git status --porcelain)"
  if [[ -n "$dirty" ]]; then
    warn "working tree is not clean:"; printf '%s\n' "$dirty" >&2
    n="$(wc -l <<< "$dirty" | tr -d ' ')"
    deploy_stop dirty_tree "$APP_DIR" "${n} changed file(s): $(awk 'NR <= 8 { printf "%s%s", (NR > 1 ? ", " : ""), substr($0, 4) }' <<< "$dirty")"
    # A version rollback's plan stops too: nothing after it could be shown (no target checks).
    [[ -z "$ROLLBACK_ARCHIVE" ]] || die "commit, stash, or clean the working tree before deploying"
    phase1_stop_end "dirty tree" "commit, stash, or clean the working tree before deploying"
  fi
}

# --------------------------------------------------------------------------- #
# ensurepip — the test venv's precondition (python3.X-venv on Debian/Ubuntu)
# --------------------------------------------------------------------------- #
# Debian and Ubuntu ship `ensurepip` apart from python3, in python3.X-venv; without it
# `python3 -m venv` stops with "ensurepip is not available" (a fresh Ubuntu 24.04 relay
# did exactly that: install.sh's relay mode never installed python3-venv, the main
# server's mode did). So before the test venv is built: is ensurepip there? If not,
# python3.X-venv for THIS python3 is installed (apt-get, noninteractive) and checked
# again. The one system package Phase 1 may install, PHASE1_ONLY included: the test
# gate cannot run without it, and nothing of the deploy itself has changed yet. When it
# cannot be installed the deploy stops here, with the command to run by hand.
ensure_python_venv() {
  local ver pkg out
  python3 -m ensurepip --version >/dev/null 2>&1 && return 0
  ver="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
  DEPLOY_FAIL_REASON=no_venv
  [[ "$ver" =~ ^3\.[0-9]{1,2}$ ]] \
    || die "python3 -m ensurepip is not available and the python3 version cannot be read ('${ver}') — install python3-venv by hand; nothing was changed"
  pkg="python${ver}-venv"
  command -v apt-get >/dev/null 2>&1 \
    || die "python3 -m ensurepip is not available (Debian/Ubuntu ship it in ${pkg}) and there is no apt-get here — install ${pkg} by hand; nothing was changed"
  log "python3 ${ver} has no ensurepip (Debian/Ubuntu ship it in ${pkg}) — installing ${pkg} (apt-get, noninteractive) for the test venv"
  if ! out="$(DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -y -qq --no-install-recommends "$pkg" 2>&1)"; then
    # A host whose package index never had it (no `apt-get update` since the image).
    log "apt-get install ${pkg} failed — refreshing the package index once and retrying"
    out="$( { DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 update -qq \
              && DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 install -y -qq --no-install-recommends "$pkg"; } 2>&1)" || {
      printf '%s\n' "$out" | tail -n 8 | sed 's/^/    /' >&2
      die "python3 -m ensurepip is not available and apt-get could not install ${pkg} (above) — run: apt install ${pkg}; nothing was changed"
    }
  fi
  python3 -m ensurepip --version >/dev/null 2>&1 \
    || die "${pkg} is installed but python3 -m ensurepip still fails — the test venv cannot be built; nothing was changed"
  DEPLOY_FAIL_REASON=""
  log "ensurepip available (${pkg} installed)"
}

# --------------------------------------------------------------------------- #
# The Phase 1 stamp — a real deploy of a commit an inspection just passed skips the gate
# --------------------------------------------------------------------------- #
# The recommended flow runs Phase 1 twice: `CHECK=1 redeploy` (PHASE1_ONLY), then the deploy.
# A PHASE1_ONLY run whose test gate passed — whatever its other gates reported: a real deploy
# runs those again — writes PHASE1_STAMP (root, 0600, written atomically):
#   version=1 · sha=<the commit> · constraints=<constraints_stamp> ·
#   python=<python3 version> · role=<main|relay> · [audit=red ·] at=<epoch>
# It vouches for ONE of two things: «CI is green for this commit and the smoke passed on this
# host» (run_checkout_tests + phase1_smoke), or «the whole suite passed here». The first is not
# asked again on purpose: GitHub may stop answering between the check and the deploy, and the
# deploy its owner has just confirmed would start 40 minutes of tests instead.
# A real deploy (not PHASE1_ONLY, not FORCE_TESTS=1) whose commit, constraints, python and role
# are the stamp's, within PHASE1_STAMP_TTL seconds (default 7200), skips the gate and says which
# stamp it relied on ([deploy:skip tests] + a log line). Every OTHER Phase 1 gate runs again as
# always, the migration of a copy of the database among them. audit=red: CI's Dependency Audit
# was red, and the deploy that relies on the stamp says so too. A stamp not owned by this
# deploy's uid, not 0600, or a symlink is ignored with a WARN. A relay deploying a release older
# than this block runs that release's deploy.sh (relay_handover), which knows no stamp.
TESTS_RAN=0          # the gate passed in this run: the suite here, or CI + the smoke
PHASE1_STAMP_USED="" # what the gate was skipped on (the log line, the report)
PHASE1_TESTS_LINE="not reached"   # one report line: how the gate went
declare -a PHASE1_WOULD_STOP=()   # what a real deploy stops on that PHASE1_ONLY reported

# PHASE1_ONLY: a gate a real deploy would stop on was reported instead ($1: what).
phase1_would_stop() { PHASE1_WOULD_STOP+=("$1"); }

# The stamp's fields for the checkout under test ($WT), in a fixed order.
phase1_stamp_fields() {
  local sha py
  sha="$(git -C "$WT" rev-parse HEAD 2>/dev/null)" || return 1
  [[ "$sha" =~ ^[0-9a-f]{40,64}$ ]] || return 1
  py="$(python3 -c 'import sys; print(sys.version.split()[0])' 2>/dev/null)" || return 1
  printf 'version=1\nsha=%s\nconstraints=%s\npython=%s\nrole=%s\n' \
    "$sha" "$(constraints_stamp "$WT")" "$py" "${NODE_ROLE:-main}"
}

# 0 when the stamp vouches for the checkout under test (sets PHASE1_STAMP_USED).
phase1_stamp_usable() {
  local have want at now age owner mode sha
  PHASE1_STAMP_USED=""
  # An inspection tests (and stamps) — unless its caller asked for the stamp: the bot's
  # «Обновить бота» looks again right after a finding was fixed, at the same commit.
  [[ "$PHASE1_ONLY" != "1" || "$PHASE1_REUSE_STAMP" == "1" ]] || return 1
  if [[ "$FORCE_TESTS" == "1" ]]; then
    log "tests: FORCE_TESTS=1 — running them whatever the Phase 1 stamp says"
    return 1
  fi
  (( PHASE1_STAMP_TTL > 0 )) || return 1
  [[ -e "$PHASE1_STAMP" || -L "$PHASE1_STAMP" ]] || return 1
  owner="$(stat -c %u "$PHASE1_STAMP" 2>/dev/null || true)"
  mode="$(stat -c %a "$PHASE1_STAMP" 2>/dev/null || true)"
  if [[ -L "$PHASE1_STAMP" || ! -f "$PHASE1_STAMP" || "$owner" != "$(id -u)" || "$mode" != "600" ]]; then
    warn "tests: ignoring the Phase 1 stamp ${PHASE1_STAMP} — not a regular file of uid $(id -u) with mode 0600 (uid ${owner:-?}, mode ${mode:-?})"
    return 1
  fi
  have="$(cat "$PHASE1_STAMP" 2>/dev/null)" || return 1
  want="$(phase1_stamp_fields)" || return 1
  at="$(sed -n 's/^at=\([0-9]\{1,12\}\)$/\1/p' <<< "$have")"
  if [[ -z "$at" || "$(grep -vE '^(at=|audit=red$)' <<< "$have")" != "$want" ]]; then
    log "tests: the Phase 1 stamp ${PHASE1_STAMP} is for another commit, constraints, python or role — running them"
    return 1
  fi
  now="$(date +%s)"
  age=$(( now - at ))
  if (( age < 0 || age > PHASE1_STAMP_TTL )); then
    log "tests: the Phase 1 stamp ${PHASE1_STAMP} is $(( age / 60 )) min old (PHASE1_STAMP_TTL=${PHASE1_STAMP_TTL}s) — running them"
    return 1
  fi
  sha="$(sed -n 's/^sha=//p' <<< "$have")"
  if [[ $'\n'"$have"$'\n' == *$'\naudit=red\n'* ]]; then CI_AUDIT_RED=1; fi
  PHASE1_STAMP_USED="commit ${sha:0:12}, role ${NODE_ROLE:-main}, written $(date -u -d "@${at}" '+%Y-%m-%d %H:%M:%S UTC' 2>/dev/null || printf '@%s' "$at") ($(( age / 60 )) min ago)"
  return 0
}

# PHASE1_ONLY, at its very end: the stamp, when the test gate passed. Never fatal.
phase1_stamp_write() {
  local fields dir tmp audit=""
  [[ "$PHASE1_ONLY" == "1" && "$TESTS_RAN" == "1" ]] || return 0
  if (( ${#PHASE1_WOULD_STOP[@]} > 0 )); then
    log "Phase 1: a real deploy would stop on: ${PHASE1_WOULD_STOP[*]} — the stamp vouches for the tests only"
  fi
  (( CI_AUDIT_RED == 0 )) || audit=$'audit=red\n'
  if ! fields="$(phase1_stamp_fields)"; then
    warn "Phase 1 stamp: the fields cannot be read — not written (the deploy runs the tests again)"
    return 0
  fi
  dir="$(dirname "$PHASE1_STAMP")"
  if ! tmp="$(mktemp "${dir}/.phase1-ok.XXXXXX" 2>/dev/null)"; then
    warn "Phase 1 stamp: cannot create a file in ${dir} — not written (the deploy runs the tests again)"
    return 0
  fi
  if chmod 0600 "$tmp" && printf '%s\n%sat=%s\n' "$fields" "$audit" "$(date +%s)" > "$tmp" && mv -f "$tmp" "$PHASE1_STAMP"; then
    log "Phase 1 stamp written: ${PHASE1_STAMP} — a real deploy of $(sed -n 's/^sha=//p' <<< "$fields" | cut -c1-12) within $(( PHASE1_STAMP_TTL / 60 )) min skips the tests (FORCE_TESTS=1 runs them)"
  else
    rm -f "$tmp"
    warn "Phase 1 stamp: could not be written to ${PHASE1_STAMP} (the deploy runs the tests again)"
  fi
  return 0
}

# --------------------------------------------------------------------------- #
# CI's verdict (docs/deployment.md «CI's verdict instead of the suite»)
# --------------------------------------------------------------------------- #
# GitHub has run the whole suite on the very commit this host is about to deploy, on four
# workers; here it takes 40 minutes and more on one vCPU next to production. So Phase 1 asks
# CI first (deploy/ci-verdict.py: one public request, no token, every field checked):
#   green    success                          -> the suite is skipped, phase1_smoke runs
#   audit    only the Dependency Audit is red -> as green, with a WARN and [deploy:warn ci_audit]
#   pending  still running                    -> stop ci_pending
#   failed   anything else is red             -> stop ci_failed: the jobs and the link
#   none     no run, cancelled, no network, the API's limit, an answer that does not check out,
#            origin not on github.com         -> the whole suite here, as before (CI_WHY says why)
# The order is stamp, verdict, suite; FORCE_TESTS=1 asks neither. The repository is origin's own,
# never a setting: a checkout whose origin is a copy on a disk or another host gets no verdict.
CI_QUERY_TIMEOUT=90  # seconds for the whole tool: two answers, two tries of 15 s each
CI_VERDICT=""        # green | audit | pending | failed | none
CI_REPO=""           # <owner>/<repo>
CI_SHA=""            # the commit asked about
CI_RUN=""            # the run's id
CI_WHY=""            # none: why the suite runs here
declare -a CI_JOBS=()   # failed: up to three job names
CI_JOBS_MORE=0          # … and how many more
CI_AUDIT_RED=0          # the Dependency Audit of the accepted run is red
SMOKE_DUE=0             # the suite was skipped on CI's word: phase1_smoke must run

# origin's <owner>/<repo> on github.com; 1 for any other address (never printed: it may hold a token).
ci_repo() {
  local url path
  url="$(git remote get-url origin 2>/dev/null)" || return 1
  if [[ "$url" =~ ^https://([^/@[:space:]]+@)?github\.com/([^[:space:]]+)$ ]]; then path="${BASH_REMATCH[2]}"
  elif [[ "$url" =~ ^(ssh://)?git@github\.com[:/]([^[:space:]]+)$ ]]; then path="${BASH_REMATCH[2]}"
  else return 1; fi
  path="${path%/}"; path="${path%.git}"
  [[ "$path" =~ ^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$ && "${path#*/}" != "." && "${path#*/}" != ".." ]] || return 1
  printf '%s' "$path"
}

# The one place that reaches GitHub's API: $1 <owner>/<repo>, $2 the commit. The suites of
# DEPLOY_SELFTEST replace it with an answer of their own; without that they get none.
ci_query() {
  case "${DEPLOY_SELFTEST:-0}" in 1) echo "why=DEPLOY_SELFTEST: GitHub is not asked"; return 0 ;; esac
  timeout -k 5 "$CI_QUERY_TIMEOUT" python3 -I "$WT/deploy/ci-verdict.py" "$1" "$2"
}

# Sets CI_VERDICT and what belongs to it. Never fatal: whatever goes wrong here is «none».
ci_verdict() {
  local out rc=0 key value said=""
  CI_VERDICT=none; CI_RUN=""; CI_WHY=""; CI_JOBS=(); CI_JOBS_MORE=0
  if [[ "$FORCE_TESTS" == "1" ]]; then CI_WHY="FORCE_TESTS=1"; return 0; fi
  if ! CI_REPO="$(ci_repo)"; then CI_WHY="origin is not a repository on github.com: CI has no verdict"; return 0; fi
  if ! CI_SHA="$(git -C "$WT" rev-parse HEAD 2>/dev/null)" || [[ ! "$CI_SHA" =~ ^[0-9a-f]{40,64}$ ]]; then
    CI_WHY="the commit of the checkout cannot be read"; return 0
  fi
  # A relay going back to a release of before this block (DEPLOY_ROLLBACK=1).
  if [[ ! -f "$WT/deploy/ci-verdict.py" || ! -f "$WT/deploy/phase1-smoke.py" ]]; then
    CI_WHY="the checkout has no deploy/ci-verdict.py (an older release)"; return 0
  fi
  log "tests: asking GitHub what CI says about ${CI_SHA:0:12} (${CI_REPO})"
  out="$(ci_query "$CI_REPO" "$CI_SHA" 2>/dev/null)" || rc=$?
  while IFS='=' read -r key value; do
    case "$key" in
      verdict) said="$value" ;;
      run)     if [[ "$value" =~ ^[1-9][0-9]{0,17}$ ]]; then CI_RUN="$value"; fi ;;
      job)     if (( ${#CI_JOBS[@]} < 3 )); then CI_JOBS+=("${value:0:120}"); fi ;;
      more)    if [[ "$value" =~ ^[1-9][0-9]{0,3}$ ]]; then CI_JOBS_MORE="$value"; fi ;;
      why)     CI_WHY="${value:0:200}" ;;
    esac
  done <<< "$out"
  case "$said" in
    green|audit|pending|failed)
      if (( rc == 0 )) && [[ -n "$CI_RUN" ]]; then CI_VERDICT="$said"; return 0; fi ;;
  esac
  if (( rc != 0 )); then CI_WHY="the question to GitHub did not finish (exit ${rc})"; fi
  [[ -n "$CI_WHY" ]] || CI_WHY="GitHub's answer has no verdict"
}

ci_run_url() { printf 'https://github.com/%s/actions/runs/%s' "$CI_REPO" "$CI_RUN"; }

# WARN + marker: the deploy goes on, its owner learns about it (also when it relies on a stamp).
ci_audit_warn() {
  warn "CI: the job Dependency Audit is red for this commit — a published vulnerability in a pinned package; everything else passed, the deploy goes on"
  deploy_warn_marker ci_audit "Dependency Audit is red for this commit${CI_RUN:+: $(ci_run_url)}"
}

# green | audit: the suite is skipped. The smoke that stands in for it is a gate of the checks.
ci_accept() {
  step_skip tests "CI green: run ${CI_RUN}, commit ${CI_SHA:0:12}"
  log "tests: SKIPPED — CI has passed them on this commit: $(ci_run_url); a short check on this host follows (FORCE_TESTS=1 runs the suite here)"
  if [[ "$CI_VERDICT" == "audit" ]]; then CI_AUDIT_RED=1; ci_audit_warn; fi
  SMOKE_DUE=1
  PHASE1_TESTS_LINE="CI green (run ${CI_RUN}), the smoke has not passed"
  # A relay runs nothing of the bot: no venv, no PyPI.
  [[ "${NODE_ROLE:-main}" == "relay" ]] || test_venv_ensure runtime
}

# pending | failed: a deploy stops; an inspection says so and goes on to the other gates.
ci_refuse() {
  local url job names="" json=""
  url="$(ci_run_url)"
  if [[ "$CI_VERDICT" == "pending" ]]; then
    DEPLOY_FAIL_REASON=ci_pending
    phase1_stop ci_pending "$url" "CI still runs for commit ${CI_SHA:0:12} (${url}) — nothing was changed; repeat the update when it is over"
  else
    for job in ${CI_JOBS[@]+"${CI_JOBS[@]}"}; do
      names+="${names:+, }${job}"
      json+="${json:+, }$(json_str "$job" 120)"
    done
    if (( CI_JOBS_MORE > 0 )); then names+=" and ${CI_JOBS_MORE} more"; json="${json%\"} (+${CI_JOBS_MORE})\""; fi
    DEPLOY_FAIL_REASON=ci_failed
    phase1_stop ci_failed "$url" "CI failed for commit ${CI_SHA:0:12} (${url}) — nothing was changed. Failed jobs: ${names:-GitHub did not name them}" "" "[]" "[${json}]"
  fi
  DEPLOY_FAIL_REASON=""
  step_skip tests "CI ${CI_VERDICT}: run ${CI_RUN}, commit ${CI_SHA:0:12} — not run here"
  PHASE1_TESTS_LINE="not passed — CI ${CI_VERDICT} (run ${CI_RUN})"
}

# --------------------------------------------------------------------------- #
# The test venv (never the prod venv)
# --------------------------------------------------------------------------- #
# One venv, two compositions, and its .constraints-stamp names both the pins and the composition:
#   «<constraints_stamp> runtime»  constraints-hashed.txt — the smoke, the migration check
#   «<constraints_stamp> full»     and constraints-dev-hashed.txt — the suite
# `full` has all that `runtime` has and serves both; `runtime` is completed for the suite, not
# built anew. A stamp without a composition is from a deploy.sh that built nothing but `full`;
# such a deploy.sh compares the whole line, so it never takes a `runtime` venv for its own.
test_venv_ensure() {   # $1: runtime | full
  local need="$1" want_stamp have
  want_stamp="$(constraints_stamp "$WT")"
  have="$(cat "${TEST_VENV}/.constraints-stamp" 2>/dev/null || true)"
  [[ "$have" != "$want_stamp" ]] || have="${want_stamp} full"
  [[ -x "${TEST_VENV}/bin/python" ]] || have=""
  if [[ "$have" == "${want_stamp} full" || "$have" == "${want_stamp} ${need}" ]]; then
    log "reusing test venv ${TEST_VENV} (${have#* })"
    return 0
  fi
  if [[ "$have" == "${want_stamp} runtime" ]]; then
    log "completing test venv ${TEST_VENV} (runtime -> full)"
    rm -f "${TEST_VENV}/.constraints-stamp"
    DEPLOY_FAIL_REASON=no_venv
  else
    log "building test venv ${TEST_VENV} (${need}; constraints changed or venv absent)"
    ensure_python_venv
    rm -rf "$TEST_VENV"
    install -d "$(dirname "$TEST_VENV")"
    DEPLOY_FAIL_REASON=no_venv
    python3 -m venv "$TEST_VENV" \
      || die "python3 -m venv ${TEST_VENV} failed (above) — the test venv cannot be built; nothing was changed"
    "${TEST_VENV}/bin/pip" install --quiet --upgrade pip \
      || die "the test venv's pip cannot upgrade itself (above: PyPI unreachable?) — nothing was changed"
    "${TEST_VENV}/bin/pip" install --require-hashes -r "$WT/constraints-hashed.txt" \
      || die "pip install -r constraints-hashed.txt into the test venv failed (above: PyPI unreachable?) — nothing was changed"
  fi
  if [[ "$need" == "full" ]]; then
    "${TEST_VENV}/bin/pip" install --require-hashes -r "$WT/constraints-dev-hashed.txt" \
      || die "pip install -r constraints-dev-hashed.txt into the test venv failed (above: PyPI unreachable?) — nothing was changed"
  fi
  DEPLOY_FAIL_REASON=""
  printf '%s %s' "$want_stamp" "$need" > "${TEST_VENV}/.constraints-stamp"
}

# The test gate of both host roles, on the checkout that is about to be deployed —
# DEPLOY_TARGET, which is origin/main on the main server and the relay's target
# (relay_resolve_target). Sets WT (global: the EXIT trap removes it). In this order: a usable
# Phase 1 stamp, CI's verdict (above), the whole suite in the isolated worktree with the test
# venv. A failure of the suite dies with reason=tests or reason=no_venv (the result line).
run_checkout_tests() {
  WT="$(mktemp -d)"
  git worktree add --detach "$WT" "$DEPLOY_TARGET" >/dev/null
  log "worktree at ${WT} (${DEPLOY_TARGET_LABEL} ${TAG})"

  if phase1_stamp_usable; then
    step_skip tests "Phase 1 stamp: ${PHASE1_STAMP_USED}"
    log "tests: SKIPPED — the Phase 1 stamp ${PHASE1_STAMP} vouches for them (${PHASE1_STAMP_USED}); FORCE_TESTS=1 runs them anyway"
    PHASE1_TESTS_LINE="Phase 1 stamp (${PHASE1_STAMP_USED})"
    (( CI_AUDIT_RED == 0 )) || ci_audit_warn
    return 0
  fi

  ci_verdict
  case "$CI_VERDICT" in
    green|audit)    ci_accept; return 0 ;;
    pending|failed) ci_refuse; return 0 ;;
  esac
  log "tests: the whole suite runs on this host — ${CI_WHY}"
  test_venv_ensure full

  log "running ruff / compileall / pytest against ${DEPLOY_TARGET_LABEL}"
  # This is the one ruff call site that does NOT go through `make lint`/.venv-lint,
  # and deliberately so. The rule `make lint` exists to enforce is "never lint with
  # an ambient or prod-venv ruff"; TEST_VENV already satisfies it more strictly —
  # it is built above from constraints-dev-hashed.txt with --require-hashes, so its
  # ruff is the same pinned version verified by hash, and the stamp covers the
  # constraints files, so a ruff bump forces a rebuild here. Routing this through
  # `make lint` would build a second venv inside the throwaway worktree on every
  # deploy, turning a PyPI reachability blip into a failed deploy gate for no gain
  # in isolation. If this line ever stops using TEST_VENV, it must move to
  # `make lint` rather than back to a bare `ruff`.
  DEPLOY_FAIL_REASON=tests
  ( cd "$WT" && "${TEST_VENV}/bin/python" -m ruff check . ) \
    || die "Phase 1 gate: ruff check failed on ${DEPLOY_TARGET_LABEL} (above) — nothing was changed"
  ( cd "$WT" && "${TEST_VENV}/bin/python" -m compileall -q . ) \
    || die "Phase 1 gate: compileall failed on ${DEPLOY_TARGET_LABEL} (above) — nothing was changed"
  # INVARIANT: this test phase is DETERMINISTIC — the whole suite, in one process, in one
  # order — so Phase 1 is a real gate: a flaky pass here would silently green-light a broken
  # deploy. CI runs this very command in its job phase1-rss (`make test-rss`), before every
  # release; its job `tests` runs the same suite on every pull request, on four workers.
  #   * `-p no:cacheprovider`: never read/write a .pytest_cache. From this detached
  #     worktree pytest's rootdir/cache could resolve under $APP_DIR (/opt/vpn-service),
  #     which is not writable from the worktree; a cold first run would then diverge
  #     from warm reruns (the historical warp-split flake). Disabling the cache makes
  #     the FIRST run in a fresh worktree identical to every later run.
  #   * The order is the collection's: the same rootdir-relative paths (testpaths=["tests"]
  #     in pyproject.toml) and no pytest-randomly in constraints-dev-hashed.txt.
  #   * pytest-xdist IS in constraints-dev-hashed.txt, for CI's job `tests` alone. Without -n
  #     it does nothing, and this phase never passes -n: the host has one CPU and its memory
  #     limit is sized for ONE pytest process (phase1_limited).
  #   * pytest-timeout IS in constraints-dev-hashed.txt (per-test ceilings, see
  #     pyproject.toml). It neither reorders nor parallelises collection, so the
  #     invariant above holds; what it buys HERE is that a hung test fails this gate
  #     with a traceback instead of holding the deploy open indefinitely — which is
  #     precisely how an unbounded `journalctl` read once blocked a production run.
  #   * Every pytest here runs in a cgroup of its own with a memory limit, first in line
  #     for the OOM killer (phase1_limited, «Phase 1's pytest in a cgroup of its own»):
  #     a test that eats the host's memory is killed alone, the deploy stops with
  #     reason=tests_oom, and the bot and xray never notice.
  # How many tests the run will have, for the progress readers ([deploy:tests total=N]:
  # the bot shows «N of M» from pytest's result characters): phase1_collect_total.
  local total
  phase1_collect_total
  total="$PHASE1_TOTAL"
  [[ -z "$total" ]] || printf '[deploy:tests total=%s]\n' "$total"
  phase1_pytest "$total"
  DEPLOY_FAIL_REASON=""
  TESTS_RAN=1
  PHASE1_TESTS_LINE="the whole suite passed here (${CI_WHY})"
}

# --------------------------------------------------------------------------- #
# Phase 1's pytest in a cgroup of its own (docs/deployment.md «The memory limit of the
# Phase 1 tests»)
# --------------------------------------------------------------------------- #
# The hosts are 1 vCPU / ~1 GB RAM (961 MiB on the main server) + 2 GB swap, and Phase 1
# runs the WHOLE suite in one process, as root, next to the bot, xray, hysteria2 and
# nginx. 2026-12-04 a test with a 20 MiB parametrize argument (an 80 MB node id) took
# pytest to 2160 MB: a GLOBAL OOM (CONSTRAINT_NONE — the bot or xray could have been the
# one killed), then systemd's OOMPolicy=stop stopped vpn-bot-deploy.service with this
# script in it, and no result line was printed («Шаг деплоя: неизвестен»).
#
# Now every pytest of Phase 1 — the --collect-only count, the full run, the one re-run —
# goes through phase1_limited, which runs it in a transient scope of its own:
#
#   systemd-run --scope --quiet --collect --unit=vpn-bot-deploy-tests-<pid>-<n>-<random> \
#     -p MemoryMax=$PHASE1_TEST_MEMORY_MAX -p MemorySwapMax=$PHASE1_TEST_SWAP_MAX \
#     -p OOMPolicy=continue [-p BindsTo=<this deploy's own unit>] -- <the reader> <pytest …>
#
# * The numbers (640M / 512M). The host has ~3 GB of virtual memory (961 MiB RAM + 2 GB
#   swap) and production holds ~1.2 GB of it (RAM + swap): the tests may have up to
#   640M + 512M = 1.15 GB and production keeps its share with room to spare. A healthy
#   full run peaks at 432 MB, and CI's budget (PYTEST_RSS_BUDGET_MB, 550, the Makefile)
#   is below this ceiling, so a test that grows is stopped in CI before it reaches a
#   deploy.
# * oom_score_adj 1000 for pytest (the reader writes /proc/self/oom_score_adj in the
#   subshell that then execs it; its subprocesses inherit it): should the HOST still run
#   out of memory, the kernel's global OOM killer takes the tests first, never the bot or
#   xray. With the limit and without it (the fallback below).
# * OOMPolicy=continue on the scope: an OOM kill in it does not stop the scope, so the
#   reader — a small bash that started pytest as its child and stays at oom_score_adj 0
#   — outlives it and reads the scope's own memory.events (oom_kill) and memory.peak
#   into a state file. That is the evidence phase1_oom_seen goes by, never exit 137
#   alone: `--collect` unloads the scope the moment it is empty, so neither
#   `systemctl show -p Result` nor the cgroup's files can be read from outside after it.
# * BindsTo=<this deploy's own unit> (when it runs in a .service, as redeploy.sh starts
#   it): pytest is outside the deploy unit's cgroup now, and a `systemctl stop
#   vpn-bot-deploy` must still take it down — bound, the scope stops with the unit.
#
# The fallback (phase1_mem_probe): no systemd-run, no cgroup v2, no memory controller,
# or a probe scope that does not start or shows no numeric memory.max / memory.swap.max
# (swap accounting off): the tests run as before, without a limit, and a WARN plus
# `[deploy:warn tests_unlimited] <why>` say so. The deploy is never failed over it.
PHASE1_MEM_MODE=""             # scope | plain, set once by phase1_mem_probe
PHASE1_MEM_WHY=""              # why plain
declare -a PHASE1_SCOPE_PROPS=()
PHASE1_SCOPE_SEQ=0
# Runs INSIDE the scope (or bare, in the fallback): $1 the state file, $2 the cgroup root
# ("" = do not read it), $3 the file with this process's cgroup, then the command. The
# command runs in a subshell at oom_score_adj 1000; then the scope's oom_kill and peak.
# shellcheck disable=SC2016  # a script for `bash -c`, expanded where it runs
PHASE1_READER='state="$1" root="$2" proc="$3"
shift 3
( { echo 1000 > /proc/self/oom_score_adj; } 2>/dev/null; exec "$@" )
rc=$?
oom="" peak=""
if [ -n "$root" ]; then
  cg="$(sed -n "s/^0:://p" "$proc" 2>/dev/null | awk "NR==1")"
  if [ -n "$cg" ]; then
    oom="$(sed -n "s/^oom_kill //p" "${root}${cg}/memory.events" 2>/dev/null | awk "NR==1")"
    peak="$(head -n 1 "${root}${cg}/memory.peak" 2>/dev/null)"
  fi
fi
printf "rc=%s\noom_kill=%s\npeak=%s\n" "$rc" "$oom" "$peak" > "$state"
exit "$rc"'
# Runs inside the PROBE scope: $1 the cgroup root, $2 the file with this process's cgroup.
# One line: «memory.max=<n> memory.swap.max=<n>», or what is missing.
# shellcheck disable=SC2016  # a script for `bash -c`, expanded where it runs
PHASE1_PROBE='cg="$(sed -n "s/^0:://p" "$2" 2>/dev/null | awk "NR==1")"
d="$1$cg"
if [ -z "$cg" ]; then echo "no cgroup v2 path in $2"
elif [ ! -r "$d/memory.max" ]; then echo "no memory.max in $d"
elif [ ! -r "$d/memory.swap.max" ]; then echo "no memory.swap.max in $d (swap accounting is off)"
else echo "memory.max=$(cat "$d/memory.max") memory.swap.max=$(cat "$d/memory.swap.max")"
fi'

# This deploy's own systemd unit (redeploy.sh: vpn-bot-deploy.service), "" when it does not
# run in a .service (by hand from a shell).
phase1_own_unit() {
  local cg
  cg="$(sed -n 's/^0:://p' "$PHASE1_PROC_CGROUP" 2>/dev/null | awk 'NR==1')" || true
  cg="${cg##*/}"
  if [[ "$cg" =~ ^[A-Za-z0-9:_.@-]+\.service$ ]]; then printf '%s' "$cg"; fi
  return 0
}

# Once per run: can the tests run in a scope with the limit? Sets PHASE1_MEM_MODE (and
# PHASE1_SCOPE_PROPS / PHASE1_MEM_WHY), logs the outcome. Never fatal.
phase1_mem_probe() {
  [[ -z "$PHASE1_MEM_MODE" ]] || return 0
  local why="" out="" own controllers
  PHASE1_SCOPE_PROPS=(-p "MemoryMax=${PHASE1_TEST_MEMORY_MAX}" -p "MemorySwapMax=${PHASE1_TEST_SWAP_MAX}" -p OOMPolicy=continue)
  own="$(phase1_own_unit)"
  [[ -z "$own" ]] || PHASE1_SCOPE_PROPS+=(-p "BindsTo=${own}")
  if ! command -v systemd-run >/dev/null 2>&1; then
    why="systemd-run is not installed"
  elif [[ ! -r "${PHASE1_CGROUP_ROOT}/cgroup.controllers" ]]; then
    why="no cgroup v2 at ${PHASE1_CGROUP_ROOT} (no cgroup.controllers)"
  elif controllers="$(head -n 1 "${PHASE1_CGROUP_ROOT}/cgroup.controllers" 2>/dev/null)" \
       && ! [[ " ${controllers} " == *" memory "* ]]; then
    why="the cgroup v2 memory controller is not available (cgroup.controllers: ${controllers:-empty})"
  elif ! out="$(systemd-run --scope --quiet --collect --unit="vpn-bot-deploy-tests-probe-${BASHPID}-${RANDOM}" \
                  "${PHASE1_SCOPE_PROPS[@]}" -- bash -c "$PHASE1_PROBE" phase1-probe \
                  "$PHASE1_CGROUP_ROOT" "$PHASE1_PROC_CGROUP" 2>&1)"; then
    out="${out//$'\n'/ }"
    why="a test scope does not start: ${out:0:240}"
  elif ! [[ "$out" =~ ^memory\.max=[0-9]+\ memory\.swap\.max=[0-9]+$ ]]; then
    out="${out//$'\n'/ }"
    why="the test scope has no memory limit: ${out:0:240}"
  fi
  if [[ -z "$why" ]]; then
    PHASE1_MEM_MODE=scope
    log "tests: pytest runs in a scope of its own — MemoryMax=${PHASE1_TEST_MEMORY_MAX} MemorySwapMax=${PHASE1_TEST_SWAP_MAX} OOMPolicy=continue${own:+ BindsTo=${own}}, oom_score_adj 1000 (probe: ${out})"
    return 0
  fi
  PHASE1_MEM_MODE=plain
  PHASE1_MEM_WHY="$why"
  warn "tests: running WITHOUT a memory limit — ${why}; pytest still goes first to the OOM killer (oom_score_adj 1000)"
  deploy_warn_marker tests_unlimited "$why"
  return 0
}

# phase1_limited <state file> <command…>: the command in a scope with the limit
# (PHASE1_MEM_MODE=scope) or as before (plain), at oom_score_adj 1000 either way. The
# reader writes rc= / oom_kill= / peak= into the state file; no state file after a scope
# run means the scope did not start (systemd-run's own error is above). Returns the
# command's exit code (systemd-run's when the scope did not start).
phase1_limited() {
  local state="$1" unit rc=0
  shift
  rm -f "$state"
  phase1_mem_probe
  if [[ "$PHASE1_MEM_MODE" != "scope" ]]; then
    bash -c "$PHASE1_READER" phase1-reader "$state" "" "" "$@" || rc=$?
    return "$rc"
  fi
  PHASE1_SCOPE_SEQ=$(( PHASE1_SCOPE_SEQ + 1 ))
  unit="vpn-bot-deploy-tests-${BASHPID}-${PHASE1_SCOPE_SEQ}-${RANDOM}"
  systemd-run --scope --quiet --collect --unit="$unit" "${PHASE1_SCOPE_PROPS[@]}" -- \
    bash -c "$PHASE1_READER" phase1-reader "$state" "$PHASE1_CGROUP_ROOT" "$PHASE1_PROC_CGROUP" "$@" || rc=$?
  # Whatever a killed test left behind in the scope goes with it (a no-op once it is gone).
  systemctl stop "${unit}.scope" >/dev/null 2>&1 || true
  return "$rc"
}

# One report line (both roles' PHASE1_ONLY report): how the tests ran, memory-wise.
phase1_mem_report_line() {
  case "$PHASE1_MEM_MODE" in
    scope) printf 'tests memory      : limited — MemoryMax=%s MemorySwapMax=%s, a scope of its own, oom_score_adj 1000' \
             "$PHASE1_TEST_MEMORY_MAX" "$PHASE1_TEST_SWAP_MAX" ;;
    plain) printf 'tests memory      : NOT limited — %s (oom_score_adj 1000 only)' "$PHASE1_MEM_WHY" ;;
    *)     printf 'tests memory      : not probed (no test ran)' ;;
  esac
}

# 0 when the run behind <state file> saw an OOM kill in its scope (oom_kill > 0).
phase1_oom_seen() {
  local oom
  oom="$(sed -n 's/^oom_kill=//p' "$1" 2>/dev/null | awk 'NR==1')" || true
  [[ "$oom" =~ ^[0-9]{1,9}$ ]] && (( oom > 0 ))
}

# The stop of a pytest that went over its limit: reason=tests_oom, no re-run. $1 the state
# file, $2 the file of started node ids ("" = collection), $3 how many tests that run
# had ("" = unknown), $4 a temp dir to remove first (optional). Two FAIL lines: the node
# id of the test that was running (≤200 characters) on a line of its own, then where
# (test N of M), the limit and the peak (memory.peak, when the kernel has it) — each
# within the 300 characters a line keeps in the bot's excerpt (services/deploy_result.py
# reads both: MemoryLimitStop).
phase1_oom_die() {
  local state="$1" started="$2" total="${3:-}" tmp="${4:-}" peak where n last
  peak="$(sed -n 's/^peak=//p' "$state" 2>/dev/null | awk 'NR==1')" || true
  if [[ "$peak" =~ ^[0-9]{1,19}$ ]]; then peak="peak $(( peak / 1048576 )) MiB"; else peak="peak unknown (no memory.peak)"; fi
  if [[ -n "$started" && -s "$started" ]]; then
    n="$(wc -l < "$started")"
    n="${n//[^0-9]/}"
    last="$(tail -n 1 "$started")"
    where="at test ${n} of ${total:-?}"
    printf '[deploy][FAIL] %s\n' "Phase 1 gate: the test that was running (test ${n} of ${total:-?}): ${last:0:200}" >&2
  elif [[ -n "$started" ]]; then
    where="before its first test started"
  else
    where="while collecting the tests"
  fi
  [[ -z "$tmp" ]] || rm -rf "$tmp"
  DEPLOY_FAIL_REASON=tests_oom
  die "Phase 1 gate: pytest went over its memory limit on ${DEPLOY_TARGET_LABEL} ${where} — MemoryMax=${PHASE1_TEST_MEMORY_MAX} MemorySwapMax=${PHASE1_TEST_SWAP_MAX}, ${peak}; killed in its own cgroup (production untouched), no re-run: not a flaky test. Phase 1 stopped, nothing was changed"
}

# How many tests the run will have, for the progress readers ([deploy:tests total=N]: the
# bot shows «N of M» from pytest's result characters). Informational: a collection that
# fails here fails the run with its own message — unless it went over the memory limit,
# which stops here (tests_oom). Sets PHASE1_TOTAL ("" when unknown). Called in the main
# shell, never in $(…): the probe's verdict and a die must reach this process.
PHASE1_TOTAL=""
# The knobs of THIS deploy that its pytest never sees: the tests source deploy.sh, and a
# knob inherited from the running deploy sends them down another path than in CI (v3.8.1
# from the bot: PHASE1_REUSE_STAMP=1). tests/conftest.py strips the same names
# (DEPLOY_ENV_KNOBS; tests/test_deploy_knob_isolation.py compares the two) — but a relay's
# rollback (DEPLOY_ROLLBACK=1) runs the tests of an OLDER release with that release's
# conftest, so they are dropped here too. `export -n` in the subshell of the run: the
# variables keep their values for the functions of this script, only children lose them.
PHASE1_TESTS_UNEXPORT=(
  PHASE1_ONLY FORCE FORCE_TESTS PHASE1_STAMP PHASE1_STAMP_TTL PHASE1_REUSE_STAMP
  DRIFT_ACCEPTED SCHEMA_WAIT_TIMEOUT HY2_AUTH_BIND_TIMEOUT
  ROLLBACK_ARCHIVE ROLLBACK_LIST DEPLOY_ROLLBACK
  PHASE1_TEST_MEMORY_MAX PHASE1_TEST_SWAP_MAX DEPLOY_REF DEPLOY_HANDOVER_SHA
  ALLOW_MODEL_SWITCH ALLOW_UNIT_DRIFT ALLOW_BACKEND_CONFIG_DRIFT ALLOW_SCHEMA_DOWNGRADE ALLOW_SSH_CHANGE
)

phase1_collect_total() {
  local dir
  phase1_mem_probe
  dir="$(mktemp -d)"
  PHASE1_TOTAL="$( (export -n "${PHASE1_TESTS_UNEXPORT[@]}"; cd "$WT" && phase1_limited "${dir}/state" "${TEST_VENV}/bin/python" -m pytest --collect-only -q -p no:cacheprovider 2>/dev/null) \
                   | sed -nE 's/^([0-9]+) tests? collected.*/\1/p' | tail -n 1 || true)"
  if phase1_oom_seen "${dir}/state"; then
    phase1_oom_die "${dir}/state" "" "" "$dir"
  fi
  rm -rf "$dir"
}

# --------------------------------------------------------------------------- #
# Phase 1's pytest: ONE re-run of exactly what failed (docs/deployment.md#flaky-tests-in-phase-1)
# --------------------------------------------------------------------------- #
# A test that fails on the box and passes again by itself used to stop the deploy (he2,
# v3.2.1, one vCPU: 1 failed, 5808 passed — a progress test racing the real clock). Now:
#   * the full run is exactly what it always was (-q, -p no:cacheprovider; the cache stays
#     off, so `--lf` is out — the failed node ids come from a small plugin instead, every
#     failed report's `nodeid`, exact for a parametrized id too: no parsing of pytest's text);
#   * a run that went over its memory limit (phase1_oom_seen) stops at once with
#     reason=tests_oom — no re-run: a test that eats the host's memory is no flake;
#   * it failed with pytest's exit 1 (tests failed — never 2 interrupted / a collection
#     error, 3 internal, 4 usage, 5 no tests) and at most PHASE1_RERUN_MAX tests failed:
#     ONLY those run once more. Green -> the gate passed: a loud WARN «flaky: <ids>» now,
#     the same in DEPLOY OK, and [deploy:warn flaky_tests] for the bot (deploy_warnings).
#     Red -> it stops as before (reason=tests);
#   * more than PHASE1_RERUN_MAX failures is a broken release, not a flake: it stops
#     without a re-run.
# [deploy:tests total=N] is printed again with the re-run added, so a progress reader's
# «done of total» never goes past 100%.
# The plugin also writes the node id of every test AS IT STARTS (pytest_runtest_logstart,
# ≤200 characters, appended and flushed per test): when the run is killed, the last line
# is the test that was running, and the line count is its number.
PHASE1_RERUN_MAX=5
PHASE1_PLUGIN_NAME="vpnbot_phase1_failed"
PHASE1_FAILED_IDS_PLUGIN='"""deploy.sh Phase 1: the node id of every failed test report, and of every test as it starts."""
import os


def pytest_runtest_logstart(nodeid, location):
    out = os.environ.get("VPNBOT_PHASE1_STARTED_IDS")
    if out:
        line = nodeid[:200].replace("\n", " ").replace("\r", " ") + "\n"
        fd = os.open(out, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode("utf-8", "replace"))
        finally:
            os.close(fd)


def pytest_runtest_logreport(report):
    out = os.environ.get("VPNBOT_PHASE1_FAILED_IDS")
    if out and report.failed:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(report.nodeid + "\n")
'

# The private directory of phase1_pytest, "" while none runs: the plugin, the ids, and in tmp/
# every temporary file of the tests. A full run writes ~120 000 files (1.5 GB) and pytest keeps
# the directories of the last three: left in /tmp, they waited for systemd-tmpfiles-setup, which
# deletes them one by one at the next boot, before xray and the bot start.
# cleanup() removes it whichever way this script ends.
PHASE1_TMP=""

# pytest in $WT with the plugin from $1 (a directory), the failed ids into $2, the started
# ids into $3, through phase1_limited with the state file $4; then pytest's own arguments.
# The tests' temporary files go to $1/tmp.
phase1_pytest_run() {
  local dir="$1" ids="$2" started="$3" state="$4"
  shift 4
  mkdir -p "${dir}/tmp"
  ( export -n "${PHASE1_TESTS_UNEXPORT[@]}"
    cd "$WT" && TMPDIR="${dir}/tmp" PYTHONPATH="${dir}${PYTHONPATH:+:${PYTHONPATH}}" VPNBOT_PHASE1_FAILED_IDS="$ids" \
      VPNBOT_PHASE1_STARTED_IDS="$started" \
      phase1_limited "$state" "${TEST_VENV}/bin/python" -m pytest -q -p no:cacheprovider -p "$PHASE1_PLUGIN_NAME" "$@" )
}

phase1_pytest() {   # $1: the collected total ("" when unknown)
  local total="${1:-}" dir rc=0 n
  local -a failed=()
  phase1_mem_probe   # here, not in phase1_pytest_run's subshell: the verdict must stay
  dir="$(mktemp -d)"
  PHASE1_TMP="$dir"
  printf '%s' "$PHASE1_FAILED_IDS_PLUGIN" > "${dir}/${PHASE1_PLUGIN_NAME}.py"
  phase1_pytest_run "$dir" "${dir}/failed" "${dir}/started" "${dir}/state" || rc=$?
  if phase1_oom_seen "${dir}/state"; then
    phase1_oom_die "${dir}/state" "${dir}/started" "$total" "$dir"
  fi
  if (( rc == 0 )); then
    rm -rf "$dir"
    return 0
  fi
  if [[ "$PHASE1_MEM_MODE" == "scope" && ! -f "${dir}/state" ]]; then
    rm -rf "$dir"
    die "Phase 1 gate: the test scope did not start on ${DEPLOY_TARGET_LABEL} (systemd-run exit ${rc}, above) — nothing was changed"
  fi
  [[ ! -f "${dir}/failed" ]] || mapfile -t failed < <(awk 'NF && !seen[$0]++' "${dir}/failed")
  n=${#failed[@]}
  if (( rc != 1 || n == 0 )); then
    rm -rf "$dir"
    die "Phase 1 gate: pytest failed on ${DEPLOY_TARGET_LABEL} (above, exit ${rc}: not a test failure that can be re-run) — nothing was changed"
  fi
  if (( n > PHASE1_RERUN_MAX )); then
    rm -rf "$dir"
    die "Phase 1 gate: pytest failed on ${DEPLOY_TARGET_LABEL} (above): ${n} tests failed — more than ${PHASE1_RERUN_MAX}, a broken release rather than a flaky test; no re-run, nothing was changed"
  fi
  warn "pytest: ${n} test(s) failed — running ONLY them once more (a flaky test passes; a failure again stops here): ${failed[*]}"
  [[ -z "$total" ]] || printf '[deploy:tests total=%s]\n' "$(( total + n ))"
  rc=0
  phase1_pytest_run "$dir" "${dir}/failed-again" "${dir}/started-again" "${dir}/state" -- "${failed[@]}" || rc=$?
  if phase1_oom_seen "${dir}/state"; then
    phase1_oom_die "${dir}/state" "${dir}/started-again" "$n" "$dir"
  fi
  rm -rf "$dir"
  (( rc == 0 )) \
    || die "Phase 1 gate: pytest failed on ${DEPLOY_TARGET_LABEL} — the ${n} failed test(s) failed again when re-run alone (above): ${failed[*]}; nothing was changed"
  PHASE1_FLAKY=("${failed[@]}")
  warn "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
  warn "flaky: ${PHASE1_FLAKY[*]}"
  warn "  failed in the full run, PASSED when only they were run again — the deploy goes on."
  warn "  Fix them: DEPLOY OK repeats this, and the bot shows it with the result."
  warn "!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!"
}

# --------------------------------------------------------------------------- #
# What CI cannot know: the smoke and the migration of a copy of the live database
# --------------------------------------------------------------------------- #
# Both are gates of the step `checks`: a deploy stops before any change, PHASE1_ONLY reports
# and goes on (phase1_stop).
PHASE1_PY_OUT=""    # phase1_python: the last line of the output
DB_MIGRATION_LINE="not checked"   # one report line

# A Python process of a gate below: in $WT, under the memory limit of the tests, isolated (-I)
# and with an empty environment — no knob of this deploy, no .env, no secret reaches it.
# $1 the interpreter, then its arguments. Sets PHASE1_PY_OUT to the last line it printed, or to
# why it printed none.
phase1_python() {
  local python="$1" dir out rc=0
  shift
  phase1_mem_probe   # here, not in the $(…) below: the verdict must stay
  dir="$(mktemp -d)"
  out="$(cd "$WT" && phase1_limited "${dir}/state" env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C.UTF-8 \
           "$python" -I "$@")" || rc=$?
  PHASE1_PY_OUT="$(printf '%s\n' "$out" | tail -n 1)"
  if phase1_oom_seen "${dir}/state"; then
    rc=137
    PHASE1_PY_OUT="it went over its memory limit (MemoryMax=${PHASE1_TEST_MEMORY_MAX} MemorySwapMax=${PHASE1_TEST_SWAP_MAX})"
  elif [[ -z "$PHASE1_PY_OUT" ]]; then
    PHASE1_PY_OUT="it ended without an answer (exit ${rc})"
  fi
  rm -rf "$dir"
  return "$rc"
}

# The smoke (deploy/phase1-smoke.py): instead of the suite, when CI is green for the commit.
#   main   the runtime packages compile and all their modules import on this host. Its TLS probe
#          (ssl + certifi) is not repeated here: Phase 1 has it for the live venv and Phase 2 for
#          the new dependencies (venv_ssl_probe, assert_venv_ssl).
#   relay  the helpers of the relay role parse: bash -n, or the system's python3. The bot does
#          not run there, so neither a venv nor PyPI is needed.
phase1_smoke() {
  local entry src role shebang started=$SECONDS broken=""
  local -a python_files=()
  (( SMOKE_DUE )) || return 0
  SMOKE_DUE=0
  if [[ "${NODE_ROLE:-main}" == "relay" ]]; then
    for entry in "${OUT_OF_REPO_HELPERS[@]}"; do
      IFS='|' read -r src _ _ role _ <<< "$entry"
      [[ "$role" == "relay" && -f "$WT/$src" ]] || continue
      IFS= read -r shebang < "$WT/$src" || true
      case "$shebang" in
        '#!'*python3*) python_files+=("$src") ;;
        *) bash -n "$WT/$src" || broken+="${broken:+, }${src}" ;;
      esac
    done
    if [[ -n "$broken" ]]; then
      PHASE1_PY_OUT="bash does not parse ${broken}"
    else
      phase1_python "$(command -v python3)" "$WT/deploy/phase1-smoke.py" compile "$WT" "${python_files[@]}" || broken=python
    fi
  else
    phase1_python "${TEST_VENV}/bin/python" "$WT/deploy/phase1-smoke.py" imports "$WT" || broken=python
  fi
  if [[ -n "$broken" ]]; then
    phase1_stop smoke "" "CI is green, but the new version does not load on this host — nothing was changed: ${PHASE1_PY_OUT}"
    return 0
  fi
  TESTS_RAN=1
  PHASE1_TESTS_LINE="CI green (run ${CI_RUN}), the smoke passed here"
  log "smoke: OK in $(( SECONDS - started )) s — ${PHASE1_PY_OUT}"
}

# The state of the live database's files, one line each: «<uid>:<gid> <mode>» or «absent».
db_files_state() {
  local suffix
  for suffix in "" -wal -shm; do stat -c '%u:%g %a' "${DB_PATH}${suffix}" 2>/dev/null || echo absent; done
}

# The files of the live database are as they were ($1: db_files_state of before). SQLite gives a
# sidecar the owner of the database, whoever creates it; a root-owned one stops both readers
# («Shared-WAL DB ownership» above), so this looks, and puts it right if it ever is not so.
db_files_keep() {
  local suffix was now main=""
  while IFS= read -r was <&3 && IFS= read -r now <&4; do
    main="${main:-$was}"
    [[ "$was" != "absent" ]] || was="$main"   # the bot opened the database meanwhile
    if [[ "$now" != "absent" && "$now" != "$was" ]]; then
      warn "database: the owner or the mode of ${DB_PATH} or a sidecar changed during the check (${was} -> ${now}) — putting it back"
      fix_db_perms || true
      return 0
    fi
  done 3<<< "$1" 4<<< "$(db_files_state)"
}

# Main only: the new code migrates a COPY of the live database before anything is stopped
# (deploy/db-migration-check.py: connect() + bootstrap() of the checkout, the schema version,
# integrity_check, foreign_key_check). Whatever way the tests passed, stamp included: no suite
# has this host's rows. (v33 of #269 passed Phase 1 and failed on the live data, with the bot
# already stopped.) A version rollback does not come here: it goes back to code that ran.
db_migration_phase1() {
  local copy size need have before said rc=0
  if [[ ! -f "$DB_PATH" ]]; then
    DB_MIGRATION_LINE="not checked — no database at ${DB_PATH}"
    log "database: no file at ${DB_PATH} — nothing to migrate, the check is skipped"
    return 0
  fi
  test_venv_ensure runtime
  install -d "$DB_CHECK_ROOT"
  rm -rf "${DB_CHECK_ROOT}"/.db-check.*   # of a run that was killed; this one holds the lock
  # The copy, its WAL and the tables a migration rebuilds.
  size="$( { du -cb "$DB_PATH" "${DB_PATH}-wal" 2>/dev/null || true; } | awk 'END {print $1}')"
  need=$(( 3 * size + 67108864 ))
  have="$(fs_avail_bytes "$DB_CHECK_ROOT")"
  if (( have < need )); then
    DB_MIGRATION_LINE="not checked — no space in ${DB_CHECK_ROOT}"
    phase1_stop disk_space "$DB_CHECK_ROOT" "insufficient space in ${DB_CHECK_ROOT} for a copy of the database: need >$((need/1048576))MiB, have $((have/1048576))MiB — nothing was changed"
    return 0
  fi
  DB_CHECK_DIR="$(mktemp -d "${DB_CHECK_ROOT}/.db-check.XXXXXX")"   # 0700
  copy="${DB_CHECK_DIR}/vpn.db"
  before="$(db_files_state)"
  if ( umask 077; sqlite3 -cmd ".timeout ${SQLITE_BUSY_TIMEOUT_MS}" "$DB_PATH" ".backup '${copy}'" ) >/dev/null 2>&1 \
     && [[ -f "$copy" ]] && chmod "$DB_FILE_MODE" "$copy"; then
    # Its stderr is the bot's own logging, and that may quote rows: it stays out of the log.
    phase1_mem_probe
    phase1_python "${TEST_VENV}/bin/python" "$WT/deploy/db-migration-check.py" "$WT" "$copy" 2>/dev/null || rc=$?
    said="$PHASE1_PY_OUT"
  else
    rc=1; said="sqlite3 .backup cannot read it"
  fi
  db_check_remove
  db_files_keep "$before"
  if (( rc == 0 )) && [[ "$said" =~ ^ok\ ([0-9]+)\ ([0-9]+)$ ]]; then
    DB_MIGRATION_LINE="the new version migrates a copy of it: schema ${BASH_REMATCH[1]} -> ${BASH_REMATCH[2]}, integrity ok"
    log "database: ${DB_MIGRATION_LINE}"
    return 0
  fi
  said="${said#failed }"
  DB_MIGRATION_LINE="FAILED on a copy — ${said}"
  DEPLOY_FAIL_REASON=db_migration
  phase1_stop db_migration "$DB_PATH" "the new version does not migrate a copy of the live database — nothing was changed: ${said}"
  DEPLOY_FAIL_REASON=""
}

# =========================================================================== #
# RELAY ROLE (NODE_ROLE=relay) — see the HOST ROLE block in the header
# =========================================================================== #
# Everything a relay deploy does lives in the functions below; the main path never
# calls any of them. They sit above the DEPLOY_SELFTEST seam so
# tests/test_relay_deploy.py can drive them with stubbed systemctl/nft/sysctl/git.
#
# ERR is NOT inherited by functions (no errtrace), so inside relay_phase2 every
# mutating step routes its own failure through `|| rollback_now ...` — the same
# discipline install_out_of_repo_helpers already follows. The armed trap still
# catches INT/TERM/HUP.

# --------------------------------------------------------------------------- #
# Which revision a relay deploys — DEPLOY_REF (see the ENVIRONMENT KNOBS block)
# --------------------------------------------------------------------------- #
# The main server deploys origin/main on local main (the block above, unchanged). A
# relay follows RELEASES, by ONE engine: `redeploy.sh` by hand and the relay agent's
# `update` both end in this deploy, and both pick the same tag — the agent's
# latest_release and relay_latest_release below are one rule (RELEASE TAG RULE), run
# side by side on the same tag sets by tests/test_relay_release_tag.py.
#   target    DEPLOY_REF unset: the newest release tag · main: origin/main · a tag
#             name or a commit sha: that commit (relay_resolve_target)
#   at it     nothing to deploy (FORCE=1 redeploys it, PHASE1_ONLY=1 inspects it)
#   behind    HEAD is an ancestor of the target: Phase 1 + Phase 2, the tree goes to
#             the target DETACHED (pin_tree_detached); a rollback puts PREV_SHA back
#             detached (restore_tree_detached)
#   ahead     HEAD is a descendant of the target: a relay never goes backwards —
#             nothing to deploy, an INFO line, exit 0
#   sideways  neither: refused before any mutation
# Detached on a release tag, or ahead of one, is the normal state of a relay: Phase 1
# reports it without a WARN (the branch WARN is the main server's).
#
# The deploy.sh that runs is the TARGET's own (relay_handover): redeploy.sh extracts
# deploy.sh from origin/main, and a relay deploying an older release must not run
# newer registry code (MANAGED_HOST_FILES, OUT_OF_REPO_HELPERS) against an older tree.
# A target whose deploy.sh predates this block would follow origin/main instead — it
# lacks RELAY_REF_PROTOCOL, and the handover refuses it.
# shellcheck disable=SC2034  # read by grep (relay_handover), never by bash; the line must stay exact
RELAY_REF_PROTOCOL=1
DEPLOY_REF="${DEPLOY_REF:-}"
# Set by relay_handover for the copy it starts: the commit that copy must deploy.
DEPLOY_HANDOVER_SHA="${DEPLOY_HANDOVER_SHA:-}"
# Where relay_handover writes the target's deploy.sh (it runs from there): a file of
# its own per run — bash reads a script while it runs it, so a second deploy must never
# rewrite the file of the first. Files older than a day are removed by the next one.
HANDOVER_DIR="${HANDOVER_DIR:-/var/lib/vpn-bot-deploy/handover}"
RELAY_TARGET_SHA=""      # the full commit the relay deploys
RELAY_TARGET_NAME=""     # vX.Y.Z | origin/main | <sha>
RELAY_TARGET_KIND=""     # release (the default) | main | tag | commit
RELAY_HEAD_BEFORE=""     # HEAD as Phase 1 found it

# RELEASE TAG RULE — the newest release tag among the names on stdin, one per line in
# `git tag -l --sort=refname 'v*'` order. A release tag is vMAJOR.MINOR[.PATCH[.BUILD]]
# in ASCII digits (the agent's RELEASE_TAG_RE); `v.3.1.0`, `v3`, `v3.1.0-rc1`,
# `v3.1.0.1.2` are not. Compared as tuples of integers (the agent's _release_key:
# leading zeros do not count, a longer tuple with an equal prefix is newer); of equal
# ones the FIRST wins, like Python's max(). Prints nothing when there is none.
relay_latest_release() {
  local LC_ALL=C t best=""
  while IFS= read -r t || [[ -n "$t" ]]; do
    [[ "$t" =~ ^v[0-9]+(\.[0-9]+){1,3}$ ]] || continue
    if [[ -z "$best" ]] || release_tag_newer "$t" "$best"; then best="$t"; fi
  done
  [[ -z "$best" ]] || printf '%s\n' "$best"
  return 0
}

# 0 iff release tag $1 is newer than $2 (both already match the rule above). Digit
# strings, not shell integers: no octal for a leading zero, no 64-bit overflow.
release_tag_newer() {
  local LC_ALL=C i n x y
  local -a a b
  IFS=. read -r -a a <<< "${1#v}"
  IFS=. read -r -a b <<< "${2#v}"
  n=${#a[@]}; (( ${#b[@]} < n )) && n=${#b[@]}
  for (( i = 0; i < n; i++ )); do
    x="${a[i]#"${a[i]%%[!0]*}"}"; y="${b[i]#"${b[i]%%[!0]*}"}"
    [[ "$x" == "$y" ]] && continue
    if (( ${#x} != ${#y} )); then (( ${#x} > ${#y} )); return; fi
    [[ "$x" > "$y" ]]; return
  done
  (( ${#a[@]} > ${#b[@]} ))
}

# "latest release v3.2.0" / "origin/main" / "tag v3.0.0" / "commit 1a87f67", for messages.
relay_target_text() {
  case "$RELAY_TARGET_KIND" in
    release) printf 'latest release %s' "$RELAY_TARGET_NAME" ;;
    main)    printf 'origin/main' ;;
    *)       printf '%s %s' "$RELAY_TARGET_KIND" "$RELAY_TARGET_NAME" ;;
  esac
}

# DEPLOY_REF -> RELAY_TARGET_{SHA,NAME,KIND}, DEPLOY_TARGET (= the sha, what Phase 1
# tests) and its label. Read-only; run after the fetch. Dies on a ref that does not
# resolve — nothing has changed yet.
relay_resolve_target() {
  local ref="$DEPLOY_REF" sha=""
  if [[ -z "$ref" ]]; then
    RELAY_TARGET_KIND="release"
    RELAY_TARGET_NAME="$(git tag -l --sort=refname 'v*' | relay_latest_release)"
    [[ -n "$RELAY_TARGET_NAME" ]] \
      || STOP="relay_release" die "relay: no release tag (vX.Y[.Z[.W]]) in the repository — DEPLOY_REF=main to follow main; nothing was changed"
    sha="$(git rev-parse --verify --quiet "refs/tags/${RELAY_TARGET_NAME}^{commit}")" \
      || STOP="relay_release" die "relay: release tag ${RELAY_TARGET_NAME} does not name a commit; nothing was changed"
  elif [[ "$ref" == "main" ]]; then
    RELAY_TARGET_KIND="main"; RELAY_TARGET_NAME="origin/main"
    sha="$(git rev-parse --verify --quiet 'origin/main^{commit}')" \
      || STOP="relay_release" die "relay: origin/main does not resolve after the fetch; nothing was changed"
  else
    [[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ && "$ref" != *..* ]] \
      || STOP="relay_release" die "relay: DEPLOY_REF='${ref}' is not main, a tag name or a commit sha; nothing was changed"
    if sha="$(git rev-parse --verify --quiet "refs/tags/${ref}^{commit}")"; then
      RELAY_TARGET_KIND="tag"; RELAY_TARGET_NAME="$ref"
    elif [[ "$ref" =~ ^[0-9a-f]{7,40}$ ]] && sha="$(git rev-parse --verify --quiet "${ref}^{commit}")"; then
      RELAY_TARGET_KIND="commit"; RELAY_TARGET_NAME="$ref"
    else
      STOP="relay_release" die "relay: DEPLOY_REF='${ref}' is no tag and no commit of this repository (after the fetch); nothing was changed"
    fi
  fi
  RELAY_TARGET_SHA="$sha"
  DEPLOY_TARGET="$sha"
  DEPLOY_TARGET_LABEL="$(relay_target_text)"
  TAG="$(git rev-parse --short "$sha")"
}

# Phase 1 of a relay: fetch origin/main and the tags (forced, like the agent's fetch:
# a re-pointed tag must not fail it), resolve the target, then the gate of the table
# in the block comment. Exits 0 on "at it" (unless FORCE / PHASE1_ONLY) and on
# "ahead"; dies on "sideways" and on a dirty tree. Mutates nothing but the fetch.
relay_fetch_target() {
  local head rc
  log "fetching origin/main and the release tags"
  { deploy_git_fetch --quiet origin main && deploy_git_fetch --quiet --tags --force origin; } \
    || die "relay: git fetch failed (above) — nothing was changed"
  relay_resolve_target
  if [[ -n "$DEPLOY_HANDOVER_SHA" && "$DEPLOY_HANDOVER_SHA" != "$RELAY_TARGET_SHA" ]]; then
    STOP="relay_release" die "relay: $(relay_target_text) moved during the handover (${DEPLOY_HANDOVER_SHA:0:12} -> ${RELAY_TARGET_SHA:0:12}) — run the deploy again; nothing was changed"
  fi
  head="$(git rev-parse HEAD)"
  RELAY_HEAD_BEFORE="$head"
  BRANCH_BEFORE="$(current_branch)"
  log "relay target: $(relay_target_text) (${TAG}); the checkout is at ${head:0:12} on $(branch_text "$BRANCH_BEFORE")"

  if [[ "$DEPLOY_ROLLBACK" == "1" ]]; then
    relay_rollback_target_gate "$head"
    refuse_dirty_tree
    return 0
  fi
  if [[ "$head" == "$RELAY_TARGET_SHA" ]]; then
    if [[ "$PHASE1_ONLY" == "1" ]]; then
      log "HEAD already at $(relay_target_text) (${TAG}); PHASE1_ONLY=1: running Phase 1 checks anyway (no deploy)."
    elif [[ "$FORCE" != "1" ]]; then
      log "HEAD already at $(relay_target_text) (${TAG}); nothing to deploy. Set FORCE=1 to redeploy anyway."
      deploy_result_ok noop
      exit 0
    else
      warn "FORCE=1: redeploying although HEAD already equals $(relay_target_text) (${TAG})"
    fi
  else
    git merge-base --is-ancestor "$RELAY_TARGET_SHA" "$head" && rc=0 || rc=$?
    if (( rc == 0 )); then
      log "INFO: the checkout (${head:0:12}) is ahead of $(relay_target_text) (${TAG}) — a relay never goes backwards: nothing to deploy$( [[ "$RELAY_TARGET_KIND" != "main" ]] && printf '; DEPLOY_REF=main to follow main')"
      deploy_result_ok noop
      exit 0
    fi
    (( rc == 1 )) || STOP="relay_release" die "relay: git merge-base failed (exit ${rc}) comparing ${head:0:12} with ${TAG}; nothing was changed"
    git merge-base --is-ancestor "$head" "$RELAY_TARGET_SHA" && rc=0 || rc=$?
    if (( rc == 1 )); then
      STOP="relay_release" die "relay: the checkout (${head:0:12}) and $(relay_target_text) (${TAG}) are on different lines of history — a relay never moves sideways; nothing was changed (DEPLOY_REF=<a descendant of ${head:0:12}> to go on)"
    fi
    (( rc == 0 )) || STOP="relay_release" die "relay: git merge-base failed (exit ${rc}) comparing ${head:0:12} with ${TAG}; nothing was changed"
  fi
  refuse_dirty_tree
}

# DEPLOY_ROLLBACK=1 (the agent's `rollback`, docs/relay.md «Откат релиза»): the target is
# an OLDER release — a release tag (DEPLOY_REF), strictly BEHIND the checkout $1. The
# forward-only rule inverted: at it is nothing to do, ahead of it or sideways is refused.
relay_rollback_target_gate() {
  local head="$1" rc
  [[ "$RELAY_TARGET_KIND" == "tag" && "$RELAY_TARGET_NAME" =~ ^v[0-9]+(\.[0-9]+){1,3}$ ]] \
    || STOP="relay_release" die "relay: DEPLOY_ROLLBACK=1 goes back to a RELEASE — DEPLOY_REF must be a release tag vX.Y[.Z[.W]], got '${DEPLOY_REF:-<unset>}'; nothing was changed"
  if [[ "$head" == "$RELAY_TARGET_SHA" ]]; then
    log "HEAD already at ${RELAY_TARGET_NAME} (${TAG}); nothing to roll back."
    deploy_result_ok noop
    exit 0
  fi
  git merge-base --is-ancestor "$RELAY_TARGET_SHA" "$head" && rc=0 || rc=$?
  (( rc == 0 )) || {
    (( rc == 1 )) || STOP="relay_release" die "relay: git merge-base failed (exit ${rc}) comparing ${head:0:12} with ${TAG}; nothing was changed"
    STOP="relay_release" die "relay: ${RELAY_TARGET_NAME} (${TAG}) is not behind the checkout (${head:0:12}) — DEPLOY_ROLLBACK=1 only goes back; nothing was changed"
  }
  warn "DEPLOY_ROLLBACK=1: going BACK from ${head:0:12} to ${RELAY_TARGET_NAME} (${TAG}) — no hand-over (an older deploy.sh never goes backwards), the relay's host files stay as they are"
  return 0
}

# The deploy.sh of the target runs the deploy (see the block comment). Called once the
# target is known and before anything else happens: when THIS copy is not the
# target's, its own copy is written to a new file under HANDOVER_DIR and exec'd with
# DEPLOY_HANDOVER_SHA=<target> (the environment — DEPLOY_REF, FORCE, PHASE1_ONLY, the
# ALLOW_* knobs — goes with it). The lock is released first: the new copy takes it
# again (flock refuses a second descriptor of the same process). Refuses a target
# whose deploy.sh has no RELAY_REF_PROTOCOL — it would deploy origin/main instead.
relay_handover() {
  local self="${BASH_SOURCE[0]}" script
  [[ -z "$DEPLOY_HANDOVER_SHA" ]] || return 0
  # Going back (DEPLOY_ROLLBACK=1): the target's own deploy.sh refuses a target behind
  # the checkout, so THIS one deploys it — from the older tree's files.
  [[ "$DEPLOY_ROLLBACK" != "1" ]] || return 0
  if [[ -f "$self" ]] && git show "${RELAY_TARGET_SHA}:scripts/deploy.sh" 2>/dev/null | cmp -s - "$self"; then
    return 0
  fi
  install -d -m 0700 "$HANDOVER_DIR"
  find "$HANDOVER_DIR" -maxdepth 1 -type f -name 'deploy-*.sh' -mmin +1440 -delete 2>/dev/null || true
  script="$(mktemp "${HANDOVER_DIR}/deploy-${TAG}.XXXXXX.sh")" \
    || STOP="tmp_files ${HANDOVER_DIR}" die "relay: cannot create a file under ${HANDOVER_DIR}; nothing was changed"
  git show "${RELAY_TARGET_SHA}:scripts/deploy.sh" > "$script" \
    || STOP="relay_release" die "relay: cannot read scripts/deploy.sh of $(relay_target_text) (${TAG}); nothing was changed"
  grep -E '^RELAY_REF_PROTOCOL=1$' "$script" >/dev/null \
    || STOP="relay_release" die "relay: the deploy.sh of $(relay_target_text) (${TAG}) predates release-based relay deploys (it would deploy origin/main instead) — DEPLOY_REF=main deploys main; nothing was changed"
  log "relay: handing over to the deploy.sh of $(relay_target_text) (${TAG}) — the tree is deployed by its own code (${script})"
  if [[ -n "$LOCK_FD" ]]; then
    flock -u "$LOCK_FD" 2>/dev/null || true
    exec {LOCK_FD}>&-
  fi
  exec env DEPLOY_HANDOVER_SHA="$RELAY_TARGET_SHA" bash "$script"
}

# Phase 2 of a relay: the tree to <sha>, detached, reset --hard style (a branch the
# tree was on — local main of an older deploy — stays where it is).
pin_tree_detached() { git checkout --quiet --force --detach "$1"; }

# Relay rollback: the tree back to <sha>, detached. Prints the report line; never fails.
restore_tree_detached() {
  local sha="$1" rc
  git checkout --quiet --force --detach "$sha" >/dev/null 2>&1 && rc=0 || rc=$?
  printf 'git checkout -f --detach %s: rc=%s%s' "$sha" "$rc" \
    "$( ((rc == 0)) && printf ' (code restored, HEAD detached)' || printf ' — CODE NOT RESTORED — MANUAL ACTION REQUIRED')"
  return 0
}

# Both relay reports: where the tree is and where Phase 2 takes it. No WARN: detached
# on a release, or ahead of one, is how a relay is meant to be.
relay_ref_report_line() {
  printf 'tree              : %s at %s -> %s (%s), detached — a relay follows releases (DEPLOY_REF)' \
    "$(branch_text "$BRANCH_BEFORE")" "${RELAY_HEAD_BEFORE:0:12}" "$(relay_target_text)" "$TAG"
}

# The relay role's unit set: the basenames of every deploy/relay/*.service and
# *.timer of checkout $1, one per line (an *.example.* file is not a unit). ONE rule,
# carried verbatim by scripts/deploy.sh, scripts/install.sh (relay mode) and
# scripts/vpn-bot-host-check (role relay) — tests/test_deploy_relay_units.py pins the
# three bodies together and their sets equal. Never a hard-coded list: a unit added
# to deploy/relay/ is installed by both and expected by the check at once.
relay_unit_names() {
  local f base
  for f in "${1%/}"/deploy/relay/*.service "${1%/}"/deploy/relay/*.timer; do
    [[ -f "$f" ]] || continue
    base="${f##*/}"
    [[ "$base" == *.example.* ]] && continue
    printf '%s\n' "$base"
  done
}

# Where a unit of the set is installed: next to vpn-relay.service.
relay_unit_dst() {
  if [[ "$1" == "$RELAY_UNIT" ]]; then printf '%s\n' "$RELAY_SYSTEM_UNIT"
  else printf '%s/%s\n' "${RELAY_SYSTEM_UNIT%/*}" "$1"; fi
}

# What Phase 2 does with a unit of the set once its file is in place:
#   data-plane  vpn-relay.service — enabled and reload-or-restarted (vpn-relay-apply apply)
#   timer       enabled, and started when it is not active
#   timer-run   any other .service: the oneshot a timer of the set runs — installed
#               only, never started by hand (tests/test_deploy_relay_units.py pins
#               that every such service has its timer in deploy/relay/)
relay_unit_kind() {
  if [[ "$1" == "$RELAY_UNIT" ]]; then echo data-plane
  elif [[ "$1" == *.timer ]]; then echo timer
  else echo timer-run; fi
}

# Pre-deploy facts the relay rollback restores to, and the unit set of checkout $1
# (default APP_DIR; Phase 1 passes $WT — the target, the tree Phase 2 installs) with
# each unit's file, is-active, is-enabled and installed copy (relay_unit_state).
# Read-only.
relay_snapshot_prestate() {
  local root="${1:-$APP_DIR}" u
  RELAY_PRE_ACTIVE="$(systemctl is-active "$RELAY_UNIT" 2>/dev/null || true)"
  RELAY_PRE_ENABLED="$(systemctl is-enabled "$RELAY_UNIT" 2>/dev/null || true)"
  RELAY_PRE_FORWARD="$(sysctl -n net.ipv4.ip_forward 2>/dev/null || true)"
  RELAY_PRE_CT_MAX="$(sysctl -n "$RELAY_CT_MAX_KEY" 2>/dev/null || true)"
  RELAY_PRE_CT_EST="$(sysctl -n "$RELAY_CT_EST_KEY" 2>/dev/null || true)"
  if nft list table ip "$RELAY_TABLE" >/dev/null 2>&1; then
    RELAY_PRE_TABLE="present"
  else
    RELAY_PRE_TABLE="absent"
  fi
  if nft list table inet "$RELAY_INPUT_TABLE" >/dev/null 2>&1; then
    RELAY_PRE_INPUT_TABLE="present"
  else
    RELAY_PRE_INPUT_TABLE="absent"
  fi
  RELAY_PRE_DEADMAN="$(systemctl is-active "$RELAY_DEADMAN_TIMER" 2>/dev/null || true)"
  readarray -t RELAY_UNITS < <(relay_unit_names "$root")
  RELAY_UNIT_STATES=(); RELAY_PRE_UNIT_FILE=(); RELAY_PRE_UNIT_ACTIVE=(); RELAY_PRE_UNIT_ENABLED=()
  for u in "${RELAY_UNITS[@]}"; do
    if [[ -e "$(relay_unit_dst "$u")" ]]; then RELAY_PRE_UNIT_FILE["$u"]="present"; else RELAY_PRE_UNIT_FILE["$u"]="absent"; fi
    RELAY_PRE_UNIT_ACTIVE["$u"]="$(systemctl is-active "$u" 2>/dev/null || true)"
    RELAY_PRE_UNIT_ENABLED["$u"]="$(systemctl is-enabled "$u" 2>/dev/null || true)"
    RELAY_UNIT_STATES["$u"]="$(relay_unit_state "$root" "$u")"
  done
  RELAY_UNIT_STATE="${RELAY_UNIT_STATES[$RELAY_UNIT]:-absent}"
}

# An installed unit of the set vs the checkout's copy ($1 = checkout root, $2 = the
# unit, default vpn-relay.service):
#   absent   not installed (a fresh relay — or one installed before the unit was
#            added to deploy/relay/, like vpn-relay-resolve.* on an older relay)
#   synced   byte-identical
#   legacy   vpn-relay.service only: the hand-installed unit, its ExecStart loads a
#            ruleset file straight into nft (`nft -f /etc/vpn-relay.nft`) — the
#            expected FIRST transition to the repo, not drift
#   differs  an older repo copy (or a hand edit) — replaced like vpn-bot.service is
# In the relay role the units are INSTALLED, never drift-reported, so no state here
# is an error. (The main role never looks at deploy/relay/ at all.)
relay_unit_state() {
  local unit="${2:-$RELAY_UNIT}" src dst
  src="${1%/}/deploy/relay/${unit}"
  dst="$(relay_unit_dst "$unit")"
  if [[ ! -f "$dst" ]]; then echo "absent"
  elif cmp -s "$src" "$dst"; then echo "synced"
  elif [[ "$unit" == "$RELAY_UNIT" ]] \
      && grep -E '^[[:space:]]*ExecStart=.*nft[[:space:]]+-f[[:space:]]' "$dst" >/dev/null 2>&1; then echo "legacy"
  else echo "differs"; fi
}

relay_unit_state_text() {   # $1 state, $2 unit (default vpn-relay.service)
  local unit="${2:-$RELAY_UNIT}" src
  src="deploy/relay/${unit}"
  case "$1" in
    absent)
      case "$(relay_unit_kind "$unit")" in
        data-plane) echo "not installed — Phase 2 installs ${src} and enables it (fresh relay)" ;;
        timer)      echo "not installed — Phase 2 installs ${src}, enables it and starts it" ;;
        *)          echo "not installed — Phase 2 installs ${src} (its timer runs it; never started by hand)" ;;
      esac ;;
    synced)  echo "matches ${src}" ;;
    legacy)  echo "the hand-installed unit (loads ${RELAY_LEGACY_NFT}) — the expected first transition, NOT drift: Phase 2 replaces it with ${src} and, after a successful deploy, renames ${RELAY_LEGACY_NFT} to ${RELAY_LEGACY_NFT}.pre-repo.<ts>" ;;
    differs) echo "differs from ${src} — Phase 2 installs the repo copy verbatim (relay role: installed, not drift-reported)" ;;
    *)       echo "unknown (${1})" ;;
  esac
}

# A unit of the set, one line: where it is and what it is doing now.
relay_unit_now() {
  local u="$1" file="absent" active enabled
  [[ -e "$(relay_unit_dst "$u")" ]] && file="present"
  active="$(systemctl is-active "$u" 2>/dev/null || true)"
  enabled="$(systemctl is-enabled "$u" 2>/dev/null || true)"
  printf 'file %s, active=%s enabled=%s' "$file" "${active:-unknown}" "${enabled:-<none>}"
}

relay_unit_before() {
  local u="$1"
  printf 'file %s, active=%s enabled=%s' "${RELAY_PRE_UNIT_FILE[$u]:-unknown}" \
    "${RELAY_PRE_UNIT_ACTIVE[$u]:-unknown}" "${RELAY_PRE_UNIT_ENABLED[$u]:-<none>}"
}

# --------------------------------------------------------------------------- #
# The verify's check and an upstream that did not answer BEFORE the deploy either
# --------------------------------------------------------------------------- #
# `vpn-relay-apply check` runs every step and prints one FAIL line per failure, but
# exits with the code of the FIRST one — so, like the agent's
# only_input_filter_failures (scripts/vpn-relay-agent), the verdict is read from the
# FAIL lines. Their classes (relay_check_fail_class):
#   upstream   FAIL: TCP connect <ip>:<port> … / FAIL: TLS handshake <ip>:443 sni=… (13/14)
#   input      table inet vpnrelay_input …, … listening but filtered        (16-18)
#   table      table ip vpnrelay …                                          (10/11)
#   forward    net.ipv4.ip_forward …                                        (12)
#   conntrack  net.netfilter.nf_conntrack_* …                               (15)
#   other      anything else
# A relay whose main server is blocked on its path (TSPU) cannot pass the upstream
# probe, before or after a deploy — and no deploy can fix that. So after the restart
# the deploy does NOT roll back when ALL of these hold (relay_upstream_preexisting):
#   * the check's exit is 13 or 14 and EVERY FAIL line is of class upstream (the
#     tables, the input filter and the sysctls passed);
#   * Phase 1's check of the live relay (RELAY_LIVE_OUT, the same helper version and
#     .env) failed too, and every upstream key of the verify — "TCP connect
#     <ip>:<port>" / "TLS handshake <ip>:443 sni=<name>" — was already among ITS
#     failures: the same address, the same ports. A key Phase 1 did not have — a new
#     failure, or a target/port the deploy changed — rolls back as before.
# Then DEPLOY OK says so (WARN, the [deploy:warn upstream_preexisting] marker).
relay_check_fail_class() {
  case "$1" in
    *"FAIL: TCP connect "*|*"FAIL: TLS handshake "*) echo upstream ;;
    *vpnrelay_input*|*"listening but filtered"*)      echo input ;;
    *"table ip ${RELAY_TABLE} "*)                      echo table ;;
    *net.ipv4.ip_forward*)                             echo forward ;;
    *nf_conntrack*)                                    echo conntrack ;;
    *)                                                 echo other ;;
  esac
}

# The FAIL lines of a check output, one per line.
relay_check_fail_lines() { grep -F 'FAIL: ' <<< "$1" | grep -v -F 'check FAILED' || true; }

# The classes of the FAIL lines of $1, sorted, unique.
relay_check_fail_classes() {
  local line
  while IFS= read -r line; do
    [[ -n "$line" ]] && relay_check_fail_class "$line"
  done < <(relay_check_fail_lines "$1") | sort -u
}

# "TCP connect <ip>:<port>" / "TLS handshake <ip>:443 sni=<name>" of every upstream
# FAIL line of $1 (the reason after "failed:" left out: a timeout and a reset are the
# same unreachable upstream), sorted, unique.
relay_upstream_fail_keys() {
  relay_check_fail_lines "$1" \
    | sed -nE 's/.*FAIL: (TCP connect [^ ]+|TLS handshake [^ ]+ sni=[^ ]*) failed.*/\1/p' \
    | sort -u
}

# 0 when the verify's failure ($1 output, $2 exit) is exactly a pre-existing upstream
# failure (the block above). Reads RELAY_LIVE_OUT / RELAY_LIVE_RC from Phase 1.
relay_upstream_preexisting() {
  local post="$1" rc="$2" classes post_keys pre_keys key
  [[ "$rc" == "13" || "$rc" == "14" ]] || return 1
  classes="$(relay_check_fail_classes "$post")"
  [[ "$classes" == "upstream" ]] || return 1
  [[ "${RELAY_LIVE_RC:-0}" =~ ^[0-9]+$ ]] && (( RELAY_LIVE_RC != 0 && RELAY_LIVE_RC != 5 )) || return 1
  post_keys="$(relay_upstream_fail_keys "$post")"
  pre_keys="$(relay_upstream_fail_keys "${RELAY_LIVE_OUT:-}")"
  [[ -n "$post_keys" && -n "$pre_keys" ]] || return 1
  while IFS= read -r key; do
    grep -qxF -- "$key" <<< "$pre_keys" || return 1
  done <<< "$post_keys"
  return 0
}

# Why the verify did not take the pre-existing path, for the rollback reason (empty
# when the failure has nothing to do with the upstream).
relay_upstream_verdict_text() {
  local post="$1" rc="$2" classes
  [[ "$rc" == "13" || "$rc" == "14" ]] || return 0
  classes="$(relay_check_fail_classes "$post" | paste -sd ',' -)"
  if [[ "$classes" != "upstream" ]]; then
    printf ' — not only the upstream failed (%s)' "$classes"
  elif [[ "${RELAY_LIVE_RC:-0}" == "0" ]]; then
    printf ' — the upstream answered before the deploy: a new failure'
  else
    printf ' — not the failure Phase 1 saw (before: %s)' \
      "$(relay_upstream_fail_keys "${RELAY_LIVE_OUT:-}" | paste -sd ';' - | sed 's/;/; /g;s/^$/none/')"
  fi
}

# DEPLOY OK's verify line.
relay_verify_ok_text() {
  if [[ -n "${RELAY_UPSTREAM_PREEXISTING:-}" ]]; then
    printf 'vpn-relay-apply check: tables, input filter, sysctls OK; upstream unreachable before and after (pre-existing): %s' \
      "$RELAY_UPSTREAM_PREEXISTING"
  else
    printf 'vpn-relay-apply check OK'
  fi
}
RELAY_UPSTREAM_PREEXISTING=""

relay_live_rc_text() {
  case "$1" in
    0)  echo "PASS — the live relay already equals the render from .env (first transition: the repo reproduces the hand-made ruleset 1:1)" ;;
    10) echo "table ip ${RELAY_TABLE} absent — Phase 2 creates it" ;;
    11) echo "live table differs from the render (diff above) — Phase 2 replaces it atomically" ;;
    12) echo "net.ipv4.ip_forward is off — Phase 2 turns it on" ;;
    13) echo "the upstream does not answer on a forwarded TCP port — not caused by a deploy: Phase 2's verify accepts this same failure (WARN, DEPLOY OK) when everything else passes, and rolls back on a new one" ;;
    14) echo "TLS handshake to the upstream failed — not caused by a deploy: Phase 2's verify accepts this same failure (WARN, DEPLOY OK) when everything else passes, and rolls back on a new one (check RELAY_CHECK_SNI)" ;;
    15) echo "the table and ip_forward match; the conntrack sysctls differ from .env (RELAY_CONNTRACK_*) — Phase 2 sets them" ;;
    16) echo "table inet ${RELAY_INPUT_TABLE} absent (or present with RELAY_INPUT_FILTER=off) — Phase 2 applies the input filter; a TCP set not confirmed yet arms the 5-minute dead-man, then main's probe confirms it (or input-confirm from a NEW ssh session)" ;;
    17) echo "table inet ${RELAY_INPUT_TABLE} differs from the render (diff above) — Phase 2 replaces it; a changed TCP set needs a confirmation again (main's probe, or input-confirm)" ;;
    18) echo "a port listens on a public address but the input filter closes it — Phase 2's verify runs the same check and would ROLL BACK; open it (RELAY_INPUT_EXTRA_*), declare it (RELAY_INPUT_CLOSED_*) or bind it to loopback first" ;;
    8)  echo "no SSH port found — the input filter is never installed without one (vpn-relay-apply exit 8)" ;;
    5)  echo "could not run the live check here (exit 5: not root / tool missing)" ;;
    *)  echo "exit ${1}" ;;
  esac
}

# Phase 1, relay part. Read-only; die()s only on what Phase 2 could not survive.
# RELAY PERSONAL KEY (the block at the top): PERSONAL_KEY_ON from the checkout's
# vpn-bot-ssh-port `personal-keys`; after ssh_port_phase1 (it copies the helper), before
# the host-file scan reads the gate. Read-only.
relay_personal_key_phase1() {
  local root="${1%/}" out line n=""
  if [[ -n "$SSH_PORT_HELPER" && -f "$SSH_PORT_HELPER" ]] \
     && out="$(ssh_port_helper "$root" personal-keys 2>/dev/null)"; then
    while IFS= read -r line; do
      if [[ "$line" == personal_keys=* ]]; then n="${line#personal_keys=}"; fi
    done <<< "$out"
  fi
  if [[ ! "$n" =~ ^[0-9]+$ ]]; then
    warn "relay: could not count root's personal keys (vpn-bot-ssh-port personal-keys) — treated as none: the key-only drop-in is not installed this time"
    n=0
  fi
  RELAY_PERSONAL_KEYS="$n"
  if (( n > 0 )); then
    PERSONAL_KEY_ON="yes"
    log "relay: root's authorized_keys has ${n} personal key(s) (lines without command=) — key-only login is safe"
    return 0
  fi
  PERSONAL_KEY_ON="no"
  warn "relay: root's authorized_keys has NO personal key (only command= lines: the agent's, the jump key) — key-only login (00-vpnrelay-keyonly.conf) is NOT installed and the SSH port does NOT move until you add your own key"
  deploy_warn_marker no_personal_key "no personal key in root's authorized_keys: key-only login not enabled, the SSH port not moved — add your own key"
}

relay_phase1() {
  local rc hd hd_base hd_src hd_dst hd_state hd_policy u
  log "relay: rendering the ruleset from ${ENV_FILE} with the checkout's helper (vpn-relay-apply check --dry-run)"
  RELAY_RENDER_OUT="$(RELAY_ENV="$ENV_FILE" bash "$WT/scripts/vpn-relay-apply" check --dry-run 2>&1)" && rc=0 || rc=$?
  printf '%s\n' "$RELAY_RENDER_OUT" | sed 's/^/    /'
  if (( rc == 8 )); then
    STOP="relay_ruleset ${ENV_FILE}" die "relay: the ruleset does not render — no SSH port found, and the input filter's drop policy is never installed without one (vpn-relay-apply exit 8, see above); nothing was changed"
  fi
  (( rc == 0 )) || STOP="relay_ruleset ${ENV_FILE}" die "relay: the ruleset does not render from ${ENV_FILE} (vpn-relay-apply exit ${rc}, see above) — fix .env (template: deploy/relay/relay.env.example); nothing was changed"

  relay_snapshot_prestate "$WT"
  [[ " ${RELAY_UNITS[*]} " == *" ${RELAY_UNIT} "* ]] \
    || STOP="repo_file ${RELAY_UNIT_SRC}" die "relay: the checkout has no ${RELAY_UNIT_SRC} — refusing to deploy a relay without its data plane; nothing was changed"
  log "relay pre-state: ${RELAY_UNIT} active=${RELAY_PRE_ACTIVE:-unknown} enabled=${RELAY_PRE_ENABLED:-<not installed>}; table ip ${RELAY_TABLE} ${RELAY_PRE_TABLE}; table inet ${RELAY_INPUT_TABLE} ${RELAY_PRE_INPUT_TABLE} (dead-man ${RELAY_PRE_DEADMAN:-unknown}); net.ipv4.ip_forward=${RELAY_PRE_FORWARD:-unknown}; ${RELAY_CT_MAX_KEY}=${RELAY_PRE_CT_MAX:-unknown}; ${RELAY_CT_EST_KEY}=${RELAY_PRE_CT_EST:-unknown}"

  # Every unit of the set Phase 2 installs (deploy/relay/*.service|*.timer), each with
  # its installed copy vs the checkout's.
  log "relay units Phase 2 installs (deploy/relay/*.service|*.timer): ${RELAY_UNITS[*]}"
  for u in "${RELAY_UNITS[@]}"; do
    log "  relay unit $(relay_unit_dst "$u"): ${RELAY_UNIT_STATES[$u]} — $(relay_unit_state_text "${RELAY_UNIT_STATES[$u]}" "$u")"
  done

  # The same registry scan as the main role, filtered to this role's entries.
  helper_drift=()
  while IFS='|' read -r hd_base hd_src hd_dst hd_state hd_policy _; do
    hd_policy="${hd_policy:-absent-ok}"
    if [[ "$hd_state" == "drift" ]] || [[ "$hd_state" == "absent" && "$hd_policy" == "required" ]]; then
      helper_drift+=("${hd_base}|${hd_src}|${hd_dst}|${hd_state}")
    fi
  done < <(scan_out_of_repo_helpers "$WT")
  if [[ ${#helper_drift[@]} -gt 0 ]]; then
    log "relay helpers Phase 2 will install/refresh:"
    for hd in "${helper_drift[@]}"; do
      IFS='|' read -r hd_base _ hd_dst hd_state <<< "$hd"
      log "    ${hd_base} -> ${hd_dst} (${hd_state})"
    done
  fi

  # Host files of the relay role (MANAGED_HOST_FILES), the same gates as on main,
  # then whether they would be in effect (host invariants). Going back
  # (DEPLOY_ROLLBACK=1) they stay as they are: an older release's ssh/sysctl files
  # are not put back days later (the SSH port may have moved since).
  if [[ "$DEPLOY_ROLLBACK" == "1" ]]; then
    log "host files and host invariants: left as they are (DEPLOY_ROLLBACK=1 — a release rollback restores code, helpers and units)"
  else
    ssh_port_phase1 "$WT"
    relay_personal_key_phase1 "$WT"
    mh_ssh_comment_steps "$WT"
    host_state_phase1 "$WT"
    host_invariants_phase1 "$WT"
  fi

  # The live relay through the checkout's own `check` — informational, never a
  # gate: absent/different/forwarding-off is exactly what Phase 2 fixes. It is the
  # strongest pre-check of a first transition, though: PASS here means the repo
  # renders the very ruleset the hand-made relay is running.
  RELAY_LIVE_OUT="$(RELAY_ENV="$ENV_FILE" bash "$WT/scripts/vpn-relay-apply" check 2>&1)" && RELAY_LIVE_RC=0 || RELAY_LIVE_RC=$?
  if [[ "$RELAY_LIVE_RC" == "0" ]]; then
    log "relay live check (checkout's helper): $(relay_live_rc_text 0)"
  else
    printf '%s\n' "$RELAY_LIVE_OUT" | sed 's/^/    /' >&2
    warn "relay live check (checkout's helper): $(relay_live_rc_text "$RELAY_LIVE_RC")"
    # check exits with its FIRST failure; an unreachable upstream behind an absent
    # table must still be called out, because no apply fixes it.
    if printf '%s\n' "$RELAY_LIVE_OUT" | grep -E 'FAIL: (TCP connect|TLS handshake)' >/dev/null; then
      warn "  the upstream probe failed BEFORE the deploy: $(relay_upstream_fail_keys "$RELAY_LIVE_OUT" | paste -sd ';' - | sed 's/;/; /g')"
      warn "  Phase 2 does not roll back on exactly this (pre-existing) failure — it does on a new one, or on any other failure of the check"
    fi
    if printf '%s\n' "$RELAY_LIVE_OUT" | grep -E 'FAIL: .* listening but filtered' >/dev/null; then
      warn "  a port listens on a public address but the input filter would close it — Phase 2's verify would roll back the deploy"
    fi
  fi
}

relay_phase1_report() {
  local head_sha uptodate=""
  head_sha="$(git rev-parse --short HEAD)"
  [[ "$head_sha" == "$TAG" ]] && uptodate=" (already up to date)"
  printf '\n===== PHASE 1 REPORT — RELAY (PHASE1_ONLY=1 — no mutations performed) =====\n'
  printf '  checkout          : %s -> %s %s%s\n' "$head_sha" "$(relay_target_text)" "$TAG" "$uptodate"
  printf '  %s\n' "$(relay_ref_report_line)"
  printf '  host role         : relay (NODE_ROLE=relay in %s)\n' "$ENV_FILE"
  case "$PERSONAL_KEY_ON" in
    yes) printf '  personal keys     : %s in root'"'"'s authorized_keys — key-only login is installed\n' "$RELAY_PERSONAL_KEYS" ;;
    no)  printf '  personal keys     : NONE (only command= lines) — key-only login NOT installed, the SSH port NOT moved\n' ;;
    *)   printf '  personal keys     : not asked (a release rollback leaves the host files as they are)\n' ;;
  esac
  printf '  tests             : %s\n' "$PHASE1_TESTS_LINE"
  printf '  %s\n' "$(phase1_mem_report_line)"
  printf '  %s\n' "$(mtproxy_run_user_report_line)"
  printf '  not on this host  : vpn-bot, vpn-bot-subscription, hy2_auth, the DB, Xray, AmneziaWG,\n'
  printf '                      WARP, Telegram — main-only checks skipped, none of it is touched\n'

  printf '\n  --- .env -> ruleset (checkout: vpn-relay-apply check --dry-run) ---\n'
  printf '%s\n' "$RELAY_RENDER_OUT" | sed 's/^/    /'
  printf '\n  --- Ruleset Phase 2 applies (checkout: vpn-relay-apply show) ---\n'
  RELAY_ENV="$ENV_FILE" bash "$WT/scripts/vpn-relay-apply" show 2>&1 | sed 's/^/    /' || true

  printf '\n  --- Pre-state (the rollback restores exactly this) ---\n'
  printf '    %-24s : active=%s enabled=%s\n' "$RELAY_UNIT" "${RELAY_PRE_ACTIVE:-unknown}" "${RELAY_PRE_ENABLED:-<not installed>}"
  local u
  for u in "${RELAY_UNITS[@]}"; do
    [[ "$u" == "$RELAY_UNIT" ]] && continue
    printf '    %-24s : %s\n' "$u" "$(relay_unit_before "$u")"
  done
  printf '    %-24s : %s\n' "table ip ${RELAY_TABLE}" "$RELAY_PRE_TABLE"
  printf '    %-24s : %s (dead-man %s: %s)\n' "table inet ${RELAY_INPUT_TABLE}" "$RELAY_PRE_INPUT_TABLE" \
    "$RELAY_DEADMAN_TIMER" "${RELAY_PRE_DEADMAN:-unknown}"
  printf '    %-24s : %s\n' "net.ipv4.ip_forward" "${RELAY_PRE_FORWARD:-unknown}"
  printf '    %-24s : nf_conntrack_max=%s nf_conntrack_tcp_timeout_established=%s\n' "net.netfilter conntrack" \
    "${RELAY_PRE_CT_MAX:-unknown}" "${RELAY_PRE_CT_EST:-unknown}"
  if [[ -e "$RELAY_LEGACY_NFT" ]]; then
    printf '    %-24s : present (hand-installed; renamed to .pre-repo.<ts> after a successful deploy)\n' "$RELAY_LEGACY_NFT"
  else
    printf '    %-24s : absent\n' "$RELAY_LEGACY_NFT"
  fi

  printf '\n  --- Units (deploy/relay/*.service|*.timer -> %s/, installed verbatim) ---\n' "${RELAY_SYSTEM_UNIT%/*}"
  for u in "${RELAY_UNITS[@]}"; do
    printf '    %-26s : %s — %s\n' "$u" "${RELAY_UNIT_STATES[$u]:-unknown}" "$(relay_unit_state_text "${RELAY_UNIT_STATES[$u]:-}" "$u")"
  done

  printf '\n  --- Helper (OUT_OF_REPO_HELPERS, role relay) ---\n'
  if [[ ${#helper_drift[@]} -gt 0 ]]; then
    local hrow hbase hsrc hdst hstate
    for hrow in "${helper_drift[@]}"; do
      IFS='|' read -r hbase hsrc hdst hstate <<< "$hrow"
      printf '    %s -> %s (%s) — Phase 2 installs it\n' "$hbase" "$hdst" "$hstate"
    done
  else
    printf '    %s matches the checkout\n' "$RELAY_HELPER"
  fi

  ssh_port_report_block
  host_state_report_block
  host_invariants_report_block

  printf '\n  --- Live relay vs the render (checkout: vpn-relay-apply check) ---\n'
  printf '%s\n' "$RELAY_LIVE_OUT" | sed 's/^/    /'
  printf '    => %s\n' "$(relay_live_rc_text "$RELAY_LIVE_RC")"

  printf '\n  --- Phase 2 (sudo bash scripts/redeploy.sh) would ---\n'
  printf '    back up the live tables + %s, every unit above, %s\n' "$RELAY_HELPER" "$RELAY_SYSCTL_FILE"
  printf '    git checkout -f --detach %s (%s); install the helpers; install every unit above verbatim (a synced one is left as it is)\n' "$TAG" "$(relay_target_text)"
  printf '    daemon-reload; enable %s and every timer; reload-or-restart %s (a running relay: reload, no stop); start a timer that is not active\n' "$RELAY_UNIT" "$RELAY_UNIT"
  printf '      (the oneshot a timer runs is never started by hand); verify with vpn-relay-apply check + one DNAT per forwarded port\n'
  printf '    input filter: a TCP set not confirmed yet (see the dry-run above) arms the 5-minute dead-man,\n'
  printf '      then main probes the ssh ports (main probe above): DEPLOY OK says CONFIRMED by main probe;\n'
  printf '      if main cannot, it says PENDING CONFIRM and why, and input-confirm must run from a NEW ssh session\n'
  printf '    any failure -> rollback (files + saved tables + dead-man state + enable/active state of every unit\n'
  printf '      + ip_forward + conntrack sysctls; a unit that was not installed before is stopped, disabled, removed)\n'
  printf '\n===================================================================\n'
}

# shellcheck disable=SC2034  # PHASE is state for the trap handlers, like arm_rollback's
arm_relay_rollback() { PHASE="armed"; trap 'relay_rollback' ERR INT TERM HUP; }

# One pre-deploy sysctl back, as a rollback report line. The value is read back:
# procps `sysctl -w` can exit 0 on a write that did not take.
relay_restore_sysctl() {
  local key="$1" val="$2" rc now
  sysctl -q -w "${key}=${val}" >/dev/null; rc=$?
  now="$(sysctl -n "$key" 2>/dev/null || true)"
  if (( rc == 0 )) && [[ "$now" == "$val" ]]; then
    echo "${key}=${val} (pre-deploy value): rc=0"
  else
    echo "${key}=${val} (pre-deploy value): rc=${rc}, now ${now:-<unreadable>} — MANUAL ACTION REQUIRED"
  fi
}

# The relay's rollback: no bot, no DB, no archive extraction into / — the files
# come back from the backup stage, the table from its `nft list` dump. Mirrors
# rollback()'s contract: fault-tolerant (set +e), always reports, exits 1.
relay_rollback() {
  trap - ERR INT TERM HUP
  set +e
  local -a report=()
  local state rc line u
  warn "ROLLBACK (relay): restoring PREV_SHA=${PREV_SHA:-<unknown>} and the backed-up relay state"

  report+=("$(restore_tree_detached "$PREV_SHA")")

  # A unit that was not running before is stopped again (this run may have started
  # it; its ExecStop removes the table — the saved one, if any, comes back below).
  if [[ "$RELAY_PRE_ACTIVE" != "active" ]]; then
    systemctl stop "$RELAY_UNIT" >/dev/null 2>&1
    report+=("stop ${RELAY_UNIT} (was ${RELAY_PRE_ACTIVE:-not active} before): rc=$?")
  fi
  # Undo the enable while the deploy's unit file is still in place, so no dangling
  # multi-user.target.wants link survives a unit file that is removed below.
  if [[ "$RELAY_PRE_ENABLED" != "enabled" ]]; then
    systemctl disable --quiet "$RELAY_UNIT" >/dev/null 2>&1
    report+=("disable ${RELAY_UNIT} (was ${RELAY_PRE_ENABLED:-not installed} before): rc=$?")
  fi
  # The rest of the unit set, the same way and for the same reason (no dangling
  # timers.target.wants link): a unit that was not installed before is stopped and
  # disabled — its file is removed with the files below; a timer that was installed
  # but not active before is stopped again, one that was not enabled is disabled.
  for u in "${RELAY_UNITS[@]}"; do
    [[ "$u" == "$RELAY_UNIT" ]] && continue
    if [[ "${RELAY_PRE_UNIT_FILE[$u]:-absent}" != "present" ]]; then
      systemctl stop "$u" >/dev/null 2>&1
      report+=("stop ${u} (not installed before the deploy): rc=$?")
      systemctl disable --quiet "$u" >/dev/null 2>&1
      report+=("disable ${u} (not installed before the deploy; its file is removed below): rc=$?")
    elif [[ "$(relay_unit_kind "$u")" == "timer" ]]; then
      if [[ "${RELAY_PRE_UNIT_ACTIVE[$u]:-}" != "active" ]]; then
        systemctl stop "$u" >/dev/null 2>&1
        report+=("stop ${u} (was ${RELAY_PRE_UNIT_ACTIVE[$u]:-not active} before): rc=$?")
      fi
      if [[ "${RELAY_PRE_UNIT_ENABLED[$u]:-}" != "enabled" ]]; then
        systemctl disable --quiet "$u" >/dev/null 2>&1
        report+=("disable ${u} (was ${RELAY_PRE_UNIT_ENABLED[$u]:-not enabled} before): rc=$?")
      fi
    fi
  done

  if [[ -n "$STAGE" && -d "$STAGE" ]]; then
    # helper, units, sysctl file and the relay's MANAGED_HOST_FILES, in staging order:
    # each back from the stage, or removed when it did not exist before the deploy.
    while IFS= read -r line; do [[ -n "$line" ]] && report+=("$line"); done < <(host_files_rollback)
  else
    report+=("backup stage MISSING — helper/units/sysctl file NOT restored — MANUAL ACTION REQUIRED (archive: ${ARCHIVE:-<none>})")
  fi
  systemctl daemon-reload; report+=("daemon-reload: rc=$?")

  if [[ "$RELAY_PRE_ENABLED" == "enabled" ]]; then
    systemctl enable --quiet "$RELAY_UNIT" >/dev/null 2>&1; report+=("enable ${RELAY_UNIT} (was enabled before): rc=$?")
  fi
  if [[ "$RELAY_PRE_ACTIVE" == "active" ]]; then
    state="$(systemctl is-active "$RELAY_UNIT" 2>/dev/null || true)"
    if [[ "$state" != "active" ]]; then
      systemctl reset-failed "$RELAY_UNIT" >/dev/null 2>&1
      systemctl start "$RELAY_UNIT"; report+=("start ${RELAY_UNIT} with the restored unit (was active before, ${state:-unknown} now): rc=$?")
    else
      report+=("${RELAY_UNIT} still active (the restored unit file applies from its next start)")
    fi
  fi
  # A timer that was installed AND enabled/active before: so it is again, with its
  # restored file (the deploy never disables or stops one; this is the safety net).
  for u in "${RELAY_UNITS[@]}"; do
    [[ "$(relay_unit_kind "$u")" == "timer" && "${RELAY_PRE_UNIT_FILE[$u]:-}" == "present" ]] || continue
    if [[ "${RELAY_PRE_UNIT_ENABLED[$u]:-}" == "enabled" && "$(systemctl is-enabled "$u" 2>/dev/null || true)" != "enabled" ]]; then
      systemctl enable --quiet "$u" >/dev/null 2>&1; report+=("enable ${u} (was enabled before): rc=$?")
    fi
    if [[ "${RELAY_PRE_UNIT_ACTIVE[$u]:-}" == "active" && "$(systemctl is-active "$u" 2>/dev/null || true)" != "active" ]]; then
      systemctl start "$u" >/dev/null 2>&1; report+=("start ${u} with the restored unit (was active before): rc=$?")
    fi
  done

  # The table exactly as it was — applied LAST so it is what stays live, in one
  # transaction (create-if-missing + delete + the dump).
  if [[ -n "$STAGE" && -s "${STAGE}${RELAY_TABLE_DUMP}" ]]; then
    { printf 'table ip %s\ndelete table ip %s\n' "$RELAY_TABLE" "$RELAY_TABLE"; cat "${STAGE}${RELAY_TABLE_DUMP}"; } | nft -f -
    rc=$?
    if (( rc == 0 )); then report+=("re-apply the saved table ip ${RELAY_TABLE}: rc=0")
    else report+=("re-apply the saved table ip ${RELAY_TABLE}: rc=${rc} — MANUAL ACTION REQUIRED (dump in ${ARCHIVE:-<no archive>}: .${RELAY_TABLE_DUMP})"); fi
  elif nft list table ip "$RELAY_TABLE" >/dev/null 2>&1; then
    nft delete table ip "$RELAY_TABLE"; report+=("delete table ip ${RELAY_TABLE} (absent before the deploy): rc=$?")
  else
    report+=("table ip ${RELAY_TABLE} absent, as before the deploy")
  fi

  # The input filter. Only a filter that was there AND not waiting for input-confirm
  # comes back; an unconfirmed one (its dead-man armed before the deploy) is removed
  # instead — restored, it could outlive its dead-man. Removing is always the safe
  # direction: sshd stays reachable without the filter.
  if [[ "$RELAY_PRE_DEADMAN" == "active" ]]; then
    if nft list table inet "$RELAY_INPUT_TABLE" >/dev/null 2>&1; then
      nft delete table inet "$RELAY_INPUT_TABLE"; rc=$?
    else
      rc=0
    fi
    report+=("table inet ${RELAY_INPUT_TABLE} was waiting for input-confirm before the deploy — removed instead of restored (lockout-safe; re-deploy and confirm): rc=${rc}")
  elif [[ -n "$STAGE" && -s "${STAGE}${RELAY_INPUT_DUMP}" ]]; then
    { printf 'table inet %s\ndelete table inet %s\n' "$RELAY_INPUT_TABLE" "$RELAY_INPUT_TABLE"; cat "${STAGE}${RELAY_INPUT_DUMP}"; } | nft -f -
    rc=$?
    if (( rc == 0 )); then report+=("re-apply the saved table inet ${RELAY_INPUT_TABLE}: rc=0")
    else report+=("re-apply the saved table inet ${RELAY_INPUT_TABLE}: rc=${rc} — MANUAL ACTION REQUIRED (dump in ${ARCHIVE:-<no archive>}: .${RELAY_INPUT_DUMP})"); fi
  elif nft list table inet "$RELAY_INPUT_TABLE" >/dev/null 2>&1; then
    nft delete table inet "$RELAY_INPUT_TABLE"; report+=("delete table inet ${RELAY_INPUT_TABLE} (absent before the deploy): rc=$?")
  else
    report+=("table inet ${RELAY_INPUT_TABLE} absent, as before the deploy")
  fi
  # Whatever the restored filter is, it is not waiting for a confirmation any more:
  # a dead-man the deploy's apply armed must not take it off in 5 minutes.
  systemctl stop "$RELAY_DEADMAN_TIMER" >/dev/null 2>&1
  rm -f "$RELAY_INPUT_PENDING" "$RELAY_INPUT_PROBE"
  report+=("${RELAY_DEADMAN_TIMER} stopped, pending and probe notes dropped (${RELAY_INPUT_MARKER} restored with the files above): now $(systemctl is-active "$RELAY_DEADMAN_TIMER" 2>/dev/null || true)")

  if [[ "$RELAY_PRE_FORWARD" =~ ^[01]$ ]]; then
    report+=("$(relay_restore_sysctl net.ipv4.ip_forward "$RELAY_PRE_FORWARD")")
  else
    report+=("net.ipv4.ip_forward pre-deploy value unknown — left as it is")
  fi

  # The conntrack sysctls as they were before apply set them from .env. Unreadable
  # before the deploy = nf_conntrack was not loaded then: there is no value to go
  # back to, so what apply set stays (the deploy never unloads modules).
  if [[ "$RELAY_PRE_CT_MAX" =~ ^[0-9]+$ ]]; then
    report+=("$(relay_restore_sysctl "$RELAY_CT_MAX_KEY" "$RELAY_PRE_CT_MAX")")
  else
    report+=("${RELAY_CT_MAX_KEY} unreadable before the deploy (nf_conntrack not loaded) — left as it is")
  fi
  if [[ "$RELAY_PRE_CT_EST" =~ ^[0-9]+$ ]]; then
    report+=("$(relay_restore_sysctl "$RELAY_CT_EST_KEY" "$RELAY_PRE_CT_EST")")
  else
    report+=("${RELAY_CT_EST_KEY} unreadable before the deploy (nf_conntrack not loaded) — left as it is")
  fi

  report+=("${RELAY_UNIT} is-active: $(systemctl is-active "$RELAY_UNIT" 2>/dev/null || true) (before the deploy: ${RELAY_PRE_ACTIVE:-unknown})")
  # Every unit of the set, as it is left now next to how it was before the deploy.
  for u in "${RELAY_UNITS[@]}"; do
    report+=("unit ${u}: now $(relay_unit_now "$u") (before the deploy: $(relay_unit_before "$u"))")
  done
  printf '\n===== ROLLBACK REPORT (relay) =====\n' >&2
  printf '  - %s\n' "${report[@]}" >&2
  printf '===================================\n' >&2
  deploy_result_failed >&2
  exit 1
}

# install.sh's relay mode has always verified it and the agent's `update` — which ran
# that — now runs this deploy: EXACTLY ONE DNAT rule per forwarded port in the WHOLE
# ruleset. `vpn-relay-apply check` compares only its own table; a second DNAT for the
# same port in another table (/etc/nftables.conf at boot, a leftover of a hand-made
# relay) would race it. The forwarded ports are the DNAT ports of table ip vpnrelay,
# which check has just proven equal to the render from .env. One line per port that
# is wrong (and for an nft that cannot list); empty = fine.
relay_dnat_problems() {
  local own ruleset key n
  own="$(nft list table ip "$RELAY_TABLE" 2>/dev/null)" || { echo "nft list table ip ${RELAY_TABLE} failed"; return 0; }
  ruleset="$(nft list ruleset 2>/dev/null)" || { echo "nft list ruleset failed"; return 0; }
  while IFS= read -r key; do
    [[ -n "$key" ]] || continue
    n="$(grep -cE "${key} .*dnat (ip )?to" <<< "$ruleset" || true)"
    [[ "$n" == "1" ]] || printf '%s: %s DNAT rules, expected exactly 1\n' "$key" "${n:-0}"
  done < <(grep -E 'dnat (ip )?to' <<< "$own" | grep -oE '(tcp|udp) dport [0-9]+' | sort -u)
  return 0
}

# DEPLOY OK: one line per unit of the set other than vpn-relay.service (that one has
# its own line), with its installed copy before the deploy.
relay_units_ok_rows() {
  local u
  for u in "${RELAY_UNITS[@]}"; do
    [[ "$u" == "$RELAY_UNIT" ]] && continue
    if [[ "$(relay_unit_kind "$u")" == "timer" ]]; then
      printf '  unit             : %s %s, %s (before: active=%s, installed copy %s)\n' "$u" \
        "$(systemctl is-active "$u" 2>/dev/null || true)" "$(systemctl is-enabled "$u" 2>/dev/null || true)" \
        "${RELAY_PRE_UNIT_ACTIVE[$u]:-unknown}" "${RELAY_UNIT_STATES[$u]:-unknown}"
    else
      printf '  unit             : %s installed, run by its timer (installed copy %s before)\n' "$u" \
        "${RELAY_UNIT_STATES[$u]:-unknown}"
    fi
  done
}

# After a successful deploy only: the hand-installed ruleset file is no longer read
# by anything (the unit now runs vpn-relay-apply). Renamed, never deleted, so the
# operator can still compare or go back by hand. Not part of the rollback scope.
relay_retire_legacy_nft() {
  local dst
  [[ -e "$RELAY_LEGACY_NFT" ]] || return 0
  dst="${RELAY_LEGACY_NFT}.pre-repo.$(date +%Y%m%dT%H%M%S)"
  if mv -n "$RELAY_LEGACY_NFT" "$dst"; then
    log "renamed the hand-installed ${RELAY_LEGACY_NFT} -> ${dst} (no longer read; kept for reference)"
  else
    warn "could not rename ${RELAY_LEGACY_NFT} to ${dst} — harmless (nothing reads it any more), rename it by hand"
  fi
}

# Phase 2, relay. Nothing is stopped for the backup, nor later: a running relay is
# reloaded (ExecReload swaps both tables in one transaction, no ExecStop), so it keeps
# forwarding throughout; established flows keep their conntrack NAT anyway.
# conntrack-tools — what drops the tracked flows to a dead upstream after a failover
# (vpn-relay-apply's flush_flows, docs/failover.md). Best effort, after the deploy is
# over: without it a switch still happens and the clients reconnect after their own
# timeouts, so a package mirror that is down fails no deploy — DEPLOY OK says so.
case "${DEPLOY_SELFTEST:-0}" in
  1) RELAY_APT_GET="${RELAY_APT_GET:-/nonexistent/vpn-bot-selftest/apt-get}" ;;  # a test installs nothing
  *) RELAY_APT_GET="apt-get" ;;
esac
RELAY_CONNTRACK_NOTE=""
relay_ensure_conntrack() {
  local out
  if command -v conntrack >/dev/null 2>&1; then return 0; fi
  log "conntrack is not installed — installing it (apt-get, noninteractive; docs/failover.md)"
  if ! out="$(DEBIAN_FRONTEND=noninteractive "$RELAY_APT_GET" -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends conntrack 2>&1)"; then
    out="$( { DEBIAN_FRONTEND=noninteractive "$RELAY_APT_GET" -o DPkg::Lock::Timeout=120 update -qq \
              && DEBIAN_FRONTEND=noninteractive "$RELAY_APT_GET" -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends conntrack; } 2>&1)" || true
  fi
  hash -r
  if command -v conntrack >/dev/null 2>&1; then log "conntrack installed"; return 0; fi
  RELAY_CONNTRACK_NOTE="conntrack could not be installed (${out##*$'\n'}) — after a switch to another upstream the clients reconnect only after their own timeouts"
  warn "$RELAY_CONNTRACK_NOTE"
}

relay_phase2() {
  local out rc entry listing legacy_before input_status probe_why u dst units_rows nl dnat
  local -a mh_paths=() unit_paths=() helper_paths=()
  # The unit set comes from relay_snapshot_prestate (Phase 1: the checkout Phase 2
  # installs); without it there is nothing to back up or install against.
  [[ " ${RELAY_UNITS[*]} " == *" ${RELAY_UNIT} "* ]] \
    || STOP="relay_backup" die "relay: the unit set is not known (relay_snapshot_prestate did not run) — nothing was changed"
  step backup
  PREV_SHA="$(git rev-parse HEAD)"
  log "PREV_SHA=${PREV_SHA} (relay)"

  STAGE="$(make_stage_dir)" || STOP="relay_backup ${BACKUP_DIR}" die "cannot create the backup stage"
  manifest=()
  log "backing up the relay state (nothing is stopped for it)"
  # The relay's own files — EVERY helper of the relay role (vpn-relay-apply, the
  # agent: a rollback must not leave a newer agent driving an older tree), EVERY unit
  # of the set, the sysctl file — and
  # the input filter's confirmation marker (main's probe may write it during the
  # restart; a rollback puts back the one that matches the restored filter), then its
  # MANAGED_HOST_FILES — one mechanism (stage_host_paths / restore_host_paths) for
  # every file outside the checkout. A unit that is not there yet is recorded as
  # absent: the rollback removes it.
  for u in "${RELAY_UNITS[@]}"; do unit_paths+=("$(relay_unit_dst "$u")"); done
  readarray -t helper_paths < <(role_helper_dsts)
  stage_host_paths "$RELAY_HELPER" "${helper_paths[@]}" "${unit_paths[@]}" "$RELAY_SYSCTL_FILE" "$RELAY_INPUT_MARKER"
  readarray -t mh_paths < <(managed_host_stage_paths)
  stage_host_paths "${mh_paths[@]}" "$(ssh_port_state_path)"
  install -d -m0755 "${STAGE}$(dirname "$RELAY_TABLE_DUMP")"
  if nft list table ip "$RELAY_TABLE" > "${STAGE}${RELAY_TABLE_DUMP}" 2>/dev/null; then
    manifest+=("${RELAY_TABLE_DUMP#/}")
    log "  backed up the live table ip ${RELAY_TABLE} (nft list) as ${RELAY_TABLE_DUMP}"
  else
    rm -f "${STAGE}${RELAY_TABLE_DUMP}"
    [[ "$RELAY_PRE_TABLE" != "present" ]] \
      || STOP="relay_backup" die "table ip ${RELAY_TABLE} was present in Phase 1 but cannot be listed now — refusing to go on without its backup; nothing was changed"
    log "  (absent, skipped) table ip ${RELAY_TABLE}"
  fi
  if nft list table inet "$RELAY_INPUT_TABLE" > "${STAGE}${RELAY_INPUT_DUMP}" 2>/dev/null; then
    manifest+=("${RELAY_INPUT_DUMP#/}")
    log "  backed up the live table inet ${RELAY_INPUT_TABLE} (nft list) as ${RELAY_INPUT_DUMP}"
  else
    rm -f "${STAGE}${RELAY_INPUT_DUMP}"
    [[ "$RELAY_PRE_INPUT_TABLE" != "present" ]] \
      || STOP="relay_backup" die "table inet ${RELAY_INPUT_TABLE} was present in Phase 1 but cannot be listed now — refusing to go on without its backup; nothing was changed"
    log "  (absent, skipped) table inet ${RELAY_INPUT_TABLE}"
  fi
  ARCHIVE="${BACKUP_DIR}/backup-relay-${TAG}-$(date +%Y%m%dT%H%M%S).tar.gz"
  create_backup_archive "$ARCHIVE" || STOP="relay_backup ${ARCHIVE}" die "cannot write the backup archive ${ARCHIVE}; nothing was changed"
  [[ -s "$ARCHIVE" ]] || STOP="relay_backup ${ARCHIVE}" die "backup archive ${ARCHIVE} is empty; nothing was changed"
  listing="$(tar -tzf "$ARCHIVE")" || STOP="relay_backup ${ARCHIVE}" die "cannot list the backup archive ${ARCHIVE}; nothing was changed"
  for entry in "${manifest[@]}"; do
    # grep reads to EOF (output discarded): no SIGPIPE on the printf under pipefail.
    printf '%s\n' "$listing" | grep -F "$entry" >/dev/null \
      || STOP="relay_backup ${ARCHIVE}" die "backup archive is missing ${entry}; nothing was changed"
  done
  log "backup ${ARCHIVE} verified (${#manifest[@]} entries)"

  arm_relay_rollback          # from here every failure restores the backup
  step install

  log "moving the working tree to $(relay_target_text) (${TAG}), detached"
  pin_tree_detached "$RELAY_TARGET_SHA" || rollback_now "git checkout -f --detach ${RELAY_TARGET_SHA} failed"

  # The registry mechanism, role-filtered: installs/refreshes vpn-relay-apply
  # (required on a relay) and nothing else; its failures reach relay_rollback.
  install_out_of_repo_helpers
  if [[ "$DEPLOY_ROLLBACK" != "1" ]]; then
    ssh_port_phase2_pre
    install_managed_host_files
    # The migration state, before the restart below: vpn-relay-apply then takes the ssh
    # ports from the listening sockets (a step changes them: the filter follows).
    ssh_port_phase2_post
  fi

  # The whole unit set, each verbatim (a copy that already matches is left as it is).
  for u in "${RELAY_UNITS[@]}"; do
    dst="$(relay_unit_dst "$u")"
    if [[ "$(relay_unit_state "$APP_DIR" "$u")" == "synced" ]]; then
      log "${u}: ${dst} matches deploy/relay/${u} — left as it is"
      continue
    fi
    log "installing ${u} from deploy/relay/${u} (verbatim)"
    install -m0644 "deploy/relay/${u}" "$dst" \
      || rollback_now "failed to install deploy/relay/${u} to ${dst}"
  done
  systemctl daemon-reload || rollback_now "systemctl daemon-reload failed"
  systemctl enable --quiet "$RELAY_UNIT" || rollback_now "systemctl enable ${RELAY_UNIT} failed"
  for u in "${RELAY_UNITS[@]}"; do
    [[ "$(relay_unit_kind "$u")" == "timer" ]] || continue
    systemctl enable --quiet "$u" || rollback_now "systemctl enable ${u} failed"
  done
  # reload-or-restart: a RUNNING relay is reloaded — ExecReload is the same atomic
  # `vpn-relay-apply apply` as ExecStart, with no ExecStop before it, so the tables are
  # swapped in one transaction and there is no moment without DNAT (what install.sh's
  # relay mode has always done; the hand-made unit too, once daemon-reload loaded
  # ours). A relay that is not running is started.
  step restart
  log "reload-or-restart ${RELAY_UNIT} (vpn-relay-apply apply: table ip ${RELAY_TABLE} + table inet ${RELAY_INPUT_TABLE} from .env, conntrack sysctls, ip_forward=1; a TCP set not confirmed yet: dead-man, then main's probe)"
  systemctl reload-or-restart "$RELAY_UNIT" \
    || rollback_now "${RELAY_UNIT} reload-or-restart failed — vpn-relay-apply apply exited non-zero (see: journalctl -u ${RELAY_UNIT} -n 50 --no-pager)"
  [[ "$(systemctl is-active "$RELAY_UNIT" 2>/dev/null || true)" == "active" ]] \
    || rollback_now "${RELAY_UNIT} is not active after the reload-or-restart"
  # The timers: one that is not active is started (an active one already runs the
  # file daemon-reload loaded). The oneshot a timer runs is the timer's to start —
  # never started here, so a deploy never runs e.g. `vpn-relay-apply resolve` itself.
  for u in "${RELAY_UNITS[@]}"; do
    [[ "$(relay_unit_kind "$u")" == "timer" ]] || continue
    if [[ "$(systemctl is-active "$u" 2>/dev/null || true)" == "active" ]]; then
      log "${u}: active — left running"
    else
      log "starting ${u}"
      systemctl start "$u" || rollback_now "systemctl start ${u} failed"
      [[ "$(systemctl is-active "$u" 2>/dev/null || true)" == "active" ]] \
        || rollback_now "${u} is not active after the start"
    fi
  done

  step verify
  log "verifying the relay: vpn-relay-apply check"
  out="$(RELAY_ENV="$ENV_FILE" "$RELAY_HELPER" check 2>&1)" && rc=0 || rc=$?
  printf '%s\n' "$out" | sed 's/^/    /'
  RELAY_UPSTREAM_PREEXISTING=""
  if (( rc != 0 )); then
    if relay_upstream_preexisting "$out" "$rc"; then
      RELAY_UPSTREAM_PREEXISTING="$(relay_upstream_fail_keys "$out" | paste -sd ';' - | sed 's/;/; /g')"
      warn "upstream unreachable before and after (pre-existing): ${RELAY_UPSTREAM_PREEXISTING} — the same failure as before the deploy, and nothing else of the check failed (tables, input filter, sysctls OK); a deploy can neither cause nor fix it, so it does not roll back"
    else
      (( rc == 13 || rc == 14 )) && DEPLOY_FAIL_REASON=upstream
      rollback_now "vpn-relay-apply check failed after the restart (exit ${rc}: $(relay_live_rc_text "$rc"))$(relay_upstream_verdict_text "$out" "$rc")"
    fi
  fi
  dnat="$(relay_dnat_problems)"
  [[ -z "$dnat" ]] \
    || rollback_now "not exactly one DNAT per forwarded port in the whole ruleset — ${dnat//$'\n'/; } (a DNAT outside table ip ${RELAY_TABLE}, e.g. from /etc/nftables.conf, would race the relay's)"
  log "one DNAT per forwarded port in the whole ruleset: OK"

  # Is the relay's host state in effect now? A BEATEN/MISMATCH rolls back. Not going
  # back: the older release's invariants would judge the current host files.
  [[ "$DEPLOY_ROLLBACK" == "1" ]] || host_invariants_phase2 "$APP_DIR"

  disarm
  # disarm() is a function, and bash hands a function's caller back the ERR trap it
  # had on entry (no errtrace) — so it cannot clear the trap armed above for THIS
  # frame. Clear it here, or any failure after DEPLOY OK would roll the relay back.
  trap - ERR INT TERM HUP
  legacy_before="absent"
  [[ -e "$RELAY_LEGACY_NFT" ]] && legacy_before="present"
  relay_retire_legacy_nft
  relay_ensure_conntrack
  rotate_backups
  ssh_port_after_deploy
  delete_merged_branches
  # One line from the helper: off | OK (...) | CONFIRMED by main probe (...) |
  # PENDING CONFIRM (reverts at ...) — <why main did not confirm> | ...
  input_status="$(RELAY_ENV="$ENV_FILE" "$RELAY_HELPER" input-status 2>/dev/null)" \
    || input_status="unknown (vpn-relay-apply input-status failed)"
  input_status="${input_status##*$'\n'}"
  probe_why=""
  [[ "$input_status" != "PENDING CONFIRM"*" — "* ]] || probe_why="${input_status#* — }"
  units_rows="$(relay_units_ok_rows)"; nl=$'\n'

  cat <<EOF

===== DEPLOY OK (relay) =====
  role             : relay
  deployed         : ${PREV_SHA} -> ${RELAY_TARGET_SHA} ($(relay_target_text), detached)
  backup           : ${ARCHIVE}
  unit             : ${RELAY_UNIT} active, enabled (before: active=${RELAY_PRE_ACTIVE:-unknown}, installed copy ${RELAY_UNIT_STATE:-unknown})${units_rows:+${nl}${units_rows}}
  verify           : $(relay_verify_ok_text); one DNAT per forwarded port
  input filter     : ${input_status:-unknown}
  host files       : $(host_files_summary)
  host invariants  : $(hc_summary_text)
  ${SSH_FINAL_STATUS:-ssh port: not checked}
  merged branches  : $(merged_branches_summary)
  ${RELAY_LEGACY_NFT} : ${legacy_before}$( [[ "$legacy_before" == "present" ]] && printf ' -> renamed to .pre-repo.<ts>')
EOF
  host_invariants_report_rows
  printf '=============================\n\n'
  [[ -z "$RELAY_CONNTRACK_NOTE" ]] || deploy_warn_marker conntrack_missing "$RELAY_CONNTRACK_NOTE"
  if [[ -n "$RELAY_UPSTREAM_PREEXISTING" ]]; then
    deploy_warn_marker upstream_preexisting "upstream unreachable before and after (pre-existing): ${RELAY_UPSTREAM_PREEXISTING}"
    cat <<EOF
!! upstream unreachable before and after (pre-existing): ${RELAY_UPSTREAM_PREEXISTING}
!! The relay forwards as configured, but the main server does not answer from here — it did
!! not before the deploy either. Typically the main server's address is blocked on this
!! relay's path (TSPU): check from the relay (vpn-relay-apply check), and consider the
!! failover (docs/failover.md).

EOF
  fi
  if [[ "$input_status" == "PENDING CONFIRM"* ]]; then
    cat <<EOF
!! input filter ${input_status%% — *}: the INPUT drop policy is live, guarded by a dead-man.
!! ${probe_why:-main probe: no result recorded}
!! Open a NEW ssh session to this relay and run, within 5 minutes:
!!     ${RELAY_HELPER} input-confirm
!! otherwise the filter removes itself (${RELAY_DEADMAN_TIMER} -> vpn-relay-apply input-off).
!! This session does not count: established connections always pass the filter.
!! A relay with an agent: the bot confirms it by itself — its agent call is a new ssh
!! session (through an external relay when it has to): after «Обновить агент», in the
!! health loop, or «🛡 Подтвердить входной фильтр» on the relay's card.

EOF
  fi
  deploy_result_ok
}

# The whole relay deploy: Phase 1 (read-only), then Phase 2 unless PHASE1_ONLY.
relay_deploy() {
  local avail
  [[ -z "$ROLLBACK_ARCHIVE" && "$ROLLBACK_LIST" != "1" ]] \
    || STOP="deploy_args" die "ROLLBACK_ARCHIVE / ROLLBACK_LIST apply to the main server only — a relay goes back to its previous release with DEPLOY_ROLLBACK=1 DEPLOY_REF=<tag> (the agent's rollback); nothing was changed"
  require_tools git flock systemctl tar python3 sha256sum awk df date stat nft sysctl install cmp sed mktemp
  cd "$APP_DIR" || STOP="app_dir ${APP_DIR}" die "APP_DIR ${APP_DIR} not found"
  git worktree prune >/dev/null 2>&1 || true
  install -d -m700 "$BACKUP_DIR"

  exec {LOCK_FD}>"$LOCK" || STOP="tmp_files ${LOCK}" die "cannot open lock ${LOCK}"
  flock -n "$LOCK_FD" || { DEPLOY_FAIL_REASON=busy; die "another deploy already holds ${LOCK}"; }
  # Only under the lock: a deploy refused as busy must not delete a backup the running
  # one has just pushed past BACKUP_KEEP (or is reading).
  rotate_backups
  log "host role: relay (NODE_ROLE=relay in ${ENV_FILE}) — vpn-bot, its sidecars, the DB, Xray, AmneziaWG and WARP are not part of this deploy"

  # The target (DEPLOY_REF, default the newest release; forward only), then the
  # target's own deploy.sh takes over — see "Which revision a relay deploys".
  step fetch
  relay_fetch_target
  relay_handover
  avail="$(fs_avail_bytes "$APP_DIR")"
  (( avail > 1073741824 )) || STOP="disk_space ${APP_DIR}" die "insufficient space on ${APP_DIR} FS for the test venv: need >1024MiB, have $((avail/1024/1024))MiB"

  step tests
  run_checkout_tests
  step checks
  phase1_smoke
  relay_phase1

  if [[ "$PHASE1_ONLY" == "1" ]]; then
    relay_phase1_report
    phase1_stamp_write
    log "PHASE1_ONLY=1: Phase 1 complete; NOT entering Phase 2 (nothing installed, restarted or applied)."
    deploy_result_ok
    return 0
  fi
  relay_phase2
}

# =========================================================================== #
# PHASE 1 — validate with the bot still running (zero-downtime, no rollback)
# =========================================================================== #
# Test seam: let the self-test harness source every definition above without
# running a real deploy. Never set DEPLOY_SELFTEST in production.
# shellcheck disable=SC2317  # `exit` runs when the file is executed, `return` when sourced
if [[ "${DEPLOY_SELFTEST:-0}" == "1" ]]; then return 0 2>/dev/null || exit 0; fi

step preflight
[[ "${EUID}" -eq 0 ]] || STOP="not_root" die "run as root (recommended entry point: sudo bash scripts/redeploy.sh)"

# Host role — resolved and checked before ANY mutation of either role (HOST ROLE
# block in the header). A relay leaves here for good; the main path below is the
# same code it always was and consults the role nowhere else.
resolve_node_role
role_guard
if [[ "$NODE_ROLE" == "relay" ]]; then
  relay_deploy
  exit 0
fi
[[ "$DEPLOY_ROLLBACK" != "1" ]] \
  || STOP="deploy_args" die "DEPLOY_ROLLBACK=1 applies to a relay only — the main server goes back with ROLLBACK_ARCHIVE=<backup> (docs/version-rollback.md); nothing was changed"
# DEPLOY_REF picks a relay's release; the main server always deploys origin/main on
# local main, so any other value is a mistake that must not pass silently.
[[ -z "$DEPLOY_REF" || "$DEPLOY_REF" == "main" ]] \
  || STOP="deploy_args" die "DEPLOY_REF=${DEPLOY_REF} applies to a relay only — the main server always deploys origin/main (on local main); unset it. Nothing was changed"

require_tools git sqlite3 flock systemd-analyze systemctl tar visudo python3 sha256sum \
              awk df du date journalctl stat tail

cd "$APP_DIR" || STOP="app_dir ${APP_DIR}" die "APP_DIR ${APP_DIR} not found"
git worktree prune >/dev/null 2>&1 || true
install -d -m700 "$BACKUP_DIR"
# The version rollback's list (read-only, no lock, before the rotation touches a file).
if [[ "$ROLLBACK_LIST" == "1" ]]; then
  rollback_list
  exit 0
fi

# Serialize against parallel deploys (lock lives outside the systemd RuntimeDirectory).
exec {LOCK_FD}>"$LOCK" || STOP="tmp_files ${LOCK}" die "cannot open lock ${LOCK}"
flock -n "$LOCK_FD" || { DEPLOY_FAIL_REASON=busy; die "another deploy already holds ${LOCK}"; }
# Also rotate at start so a series of failures does not pile up — but only under the
# lock: a deploy refused as busy must not delete the archive a running ROLLBACK_ARCHIVE
# restores from (its fresh backup has just pushed that archive past BACKUP_KEEP).
rotate_backups

# =========================================================================== #
# VERSION ROLLBACK (ROLLBACK_ARCHIVE) — Phase 1 in version_rollback_phase1, Phase 2
# here, inline like the deploy's own: the ERR trap only fires at this level.
# =========================================================================== #
if [[ -n "$ROLLBACK_ARCHIVE" ]]; then
  version_rollback_phase1
  if [[ "$PHASE1_ONLY" == "1" ]]; then
    log "PHASE1_ONLY=1: the rollback plan above; NOT entering Phase 2 (no systemctl stop, no mutations)."
    deploy_result_ok
    exit 0
  fi

  step backup
  PREV_SHA="$(git rev-parse HEAD)"
  SCHEMA_BEFORE="$RB_LIVE_SCHEMA"
  log "version rollback: ${PREV_SHA} -> ${RB_SHA} (${TAG}); schema ${SCHEMA_BEFORE} -> ${RB_CODE_SCHEMA}; database: ${RB_DB}"
  arm_interim                 # a failure now (or SIGINT/TERM/HUP) just restarts the bot
  log "stopping vpn-bot for a consistent backup of the CURRENT state"
  systemctl stop "$BOT_UNIT"
  # Everything this rollback may change, as it is now: a failure from here on is the
  # deploy's rollback() back to PREV_SHA from THIS archive.
  STAGE="$(make_stage_dir)"
  manifest=()
  stage_db_snapshot
  stage_path "$SYSTEM_UNIT"
  stage_host_paths "$HY2_AUTH_UNIT_DST"   # absent now = removed again by a rollback
  stage_path "$ENV_FILE"
  stage_path "$XRAY_CONF"
  stage_path "$AWG_CONF"
  stage_path "$MTPROXY_DIR"
  ARCHIVE="${BACKUP_DIR}/backup-${TAG}-$(date +%Y%m%dT%H%M%S).tar.gz"
  create_backup_archive "$ARCHIVE"
  log "backup archive ${ARCHIVE}"
  [[ -s "$ARCHIVE" ]] || { warn "backup archive is empty"; false; }
  listing="$(tar -tzf "$ARCHIVE")"
  for entry in "${manifest[@]}"; do
    printf '%s\n' "$listing" | grep -F "$entry" >/dev/null || { warn "backup archive is missing ${entry}"; false; }
  done
  log "backup verified (${#manifest[@]} entries)"
  backup_meta_write "$ARCHIVE" "$PREV_SHA" "${SCHEMA_BEFORE:-}" rollback "$TAG"

  arm_rollback                # from here, any failure is rollback(): back to PREV_SHA
  step install
  log "moving the working tree back to ${RB_SHA} (${TAG}) on local branch ${DEPLOY_BRANCH}"
  pin_tree_to_main "$RB_SHA"
  if (( RB_VENV_NEW )); then
    log "building the prod venv anew (${VENV})"
    rm -rf "$VENV"
    python3 -m venv "$VENV"
  fi
  log "snapshotting venv to ${VENV_PREV} (file-level, for a network-independent rollback)"
  rm -rf "$VENV_PREV"
  cp -a "$VENV" "$VENV_PREV"
  VENV_SNAPSHOT_DONE=1
  log "installing the target's prod dependencies"
  install_prod_deps
  "${VENV}/bin/pip" check
  assert_venv_ssl
  rb_xray_before=$(sha256_of "$XRAY_CONF"); rb_awg_before=$(sha256_of "$AWG_CONF")
  version_rollback_restore
  systemctl daemon-reload
  dataplane_after_restore "$rb_xray_before" "$rb_awg_before"
  printf '[deploy]   %s\n' "${DP_REPORT[@]}"
  [[ "$WARP_CHECK" != FAIL* ]] || rollback_now "WARP after the data plane's restart: ${WARP_CHECK}"
  # The target's own log-scan allowlist (the checkout is the target now).
  LOG_SCAN_ROOT="$APP_DIR"
  bot_start_health_poll
  step verify
  unit_set_regression_check
  nonroot_post_start_check
  resolve_expected_schema
  log "the target code is at schema_version=${SCHEMA_EXPECT}; verifying the live DB"
  verify_schema_migration "$SCHEMA_EXPECT"
  db_own_msg="$(assert_db_ownership)" && db_own_rc=0 || db_own_rc=$?
  if (( db_own_rc != 0 )); then
    printf '%s\n' "$db_own_msg" | sed 's/^/    /' >&2
    rollback_now "shared-WAL DB ownership is wrong after the rollback (see the lines above)"
  fi
  log "restarting sidecar units that were active before the rollback"
  restart_sidecar_units
  post_start_log_scan

  rm -rf "$VENV_PREV"
  rotate_backups
  disarm
  trap - ERR INT TERM HUP
  # (as on the deploy's success path: disarm, a function, cannot clear it in this frame)
  cat <<EOF

===== ROLLBACK OK =====
  model            : ${MODE}
  rolled back      : ${PREV_SHA} -> ${RB_SHA} (${TAG}, local branch ${DEPLOY_BRANCH})
  schema_version   : ${SCHEMA_BEFORE} -> ${SCHEMA_AFTER} (target ${SCHEMA_EXPECT})
  database         : $( [[ "$RB_DB" == "restore" ]] && printf 'restored from %s (records after %s are gone)' "${RB_ARCHIVE##*/}" "${BK_CREATED:-?}" || printf 'kept (no record lost)')
  ssl/certifi      : ${SSL_PROBE_POST:-not probed}
  data plane       : restarted ${DP_RESTARTED}, WARP reapplied ${WARP_REAPPLIED}, WARP check ${WARP_CHECK}
  backup (before)  : ${ARCHIVE}
  left as they are : /usr/local/sbin helpers, host files, other units — the next deploy re-syncs them
EOF
  sidecar_report_block
  printf '=======================\n\n'
  deploy_result_ok
  exit 0
fi

step fetch
fetch_origin_main

[[ -x "${VENV}/bin/python" ]] || STOP="venv_missing ${VENV}" die "prod venv missing at ${VENV}"

# SSL/certifi on the LIVE venv (current deps), for the report — never a gate here: the
# new deps are probed in Phase 2 right after their install (assert_venv_ssl).
if SSL_PROBE_PRE="$(venv_ssl_probe "$VENV")"; then
  log "ssl/certifi (live venv, current deps): ${SSL_PROBE_PRE}"
else
  warn "ssl/certifi (live venv, current deps): ${SSL_PROBE_PRE} — the running bot will hit this on its next restart; Phase 2 probes the new deps after the install and rolls back if they fail too"
fi

need_app=$(( 1073741824 + $(du -sb "$VENV" | awk '{print $1}') ))   # 1GiB + room for .venv.prev
avail_app=$(fs_avail_bytes "$APP_DIR")
(( avail_app > need_app )) || STOP="disk_space ${APP_DIR}" die "insufficient space on ${APP_DIR} FS: need >$((need_app/1024/1024))MiB, have $((avail_app/1024/1024))MiB"
avail_bak=$(fs_avail_bytes "$BACKUP_DIR")
(( avail_bak > 1073741824 )) || STOP="disk_space ${BACKUP_DIR}" die "insufficient space on ${BACKUP_DIR} FS: need >1GiB, have $((avail_bak/1024/1024))MiB"

[[ -f "${APP_DIR}/deploy/managed-units.list" ]]  || STOP="repo_file deploy/managed-units.list" die "deploy/managed-units.list is missing (refusing to guess a unit set)"
[[ -f "${APP_DIR}/deploy/log-scan-ignore.txt" ]] || STOP="repo_file deploy/log-scan-ignore.txt" die "deploy/log-scan-ignore.txt is missing"

# The bot logs to a FILE, not journald, so the post-deploy log scan reads
# ${LOG_DIR}/bot.log. If that directory is missing or empty we would silently
# scan nothing and always come up green — a false all-clear that is worse than
# no scan. Refuse to deploy blind. (Resolved from .env; default matches the code.)
LOG_DIR="$(env_val LOG_DIR)"; [[ -n "$LOG_DIR" ]] || LOG_DIR="/opt/vpn-service/logs"
[[ -d "$LOG_DIR" ]] || STOP="log_dir ${LOG_DIR}" die "LOG_DIR ${LOG_DIR} does not exist — the post-deploy log scan would read nothing; refusing to deploy blind"
[[ -n "$(ls -A "$LOG_DIR" 2>/dev/null)" ]] || STOP="log_dir ${LOG_DIR}" die "LOG_DIR ${LOG_DIR} is empty — no bot.log to scan; refusing to deploy blind"
BOT_LOG="${LOG_DIR}/bot.log"

# The test gate: CI's verdict and a smoke, or the suite in an isolated worktree --
step tests
run_checkout_tests
step checks
phase1_smoke
# The new code migrates a COPY of the live database -----------------------------
db_migration_phase1

# Model detection -----------------------------------------------------------
INCOMING_USER="$(unit_val "$WT/deploy/vpn-bot.service" User)"; [[ -n "$INCOMING_USER" ]] || INCOMING_USER="root"
if [[ -f "$SYSTEM_UNIT" ]]; then
  INSTALLED_USER="$(unit_val "$SYSTEM_UNIT" User)"; [[ -n "$INSTALLED_USER" ]] || INSTALLED_USER="root"
else
  INSTALLED_USER=""   # fresh install
fi
XRAY_APPLY_MODE="$(env_val XRAY_APPLY_MODE)"
PRIV_HELPERS="$(env_val PRIVILEGE_HELPERS_ENABLED)"
if [[ "$INCOMING_USER" == "root" ]]; then MODE="api-root"; else MODE="helper-nonroot"; fi
log "model: incoming User=${INCOMING_USER} installed User=${INSTALLED_USER:-<none>} -> MODE=${MODE}"
log ".env: XRAY_APPLY_MODE=${XRAY_APPLY_MODE:-<unset>} PRIVILEGE_HELPERS_ENABLED=${PRIV_HELPERS:-<unset>}"

# Resolve backend unit names + modular-protocol gates from .env, and locate the
# MTProxy managed drop-in (see resolve_backend_units in the definitions above).
resolve_backend_units
resolve_warp_srcs
mtproxy_run_user_plan
log "$(mtproxy_run_user_report_line)"

# Pre-flight compatibility matrix (incoming unit vs .env) --------------------
python_optimize_check
api="no";     [[ "$XRAY_APPLY_MODE" == "api" ]] && api="yes"
helpers="no"; is_true "$PRIV_HELPERS" && helpers="yes"
if [[ "$api" == "yes" && "$helpers" == "yes" ]]; then
  phase1_stop env_model "$ENV_FILE" "incompatible .env: XRAY_APPLY_MODE=api and PRIVILEGE_HELPERS_ENABLED=true are mutually exclusive (the bot refuses to start). Fix ${ENV_FILE} before deploying."
fi
if [[ "$api" == "yes" && "$INCOMING_USER" != "root" ]]; then
  phase1_stop env_model "$ENV_FILE" "the PR unit runs as User=${INCOMING_USER} but ${ENV_FILE} has XRAY_APPLY_MODE=api (requires root). This PR changes the privilege model. Update .env: set XRAY_APPLY_MODE=restart (or reload) and PRIVILEGE_HELPERS_ENABLED=true, then re-run."
fi
if [[ "$helpers" == "yes" && "$INCOMING_USER" == "root" ]]; then
  phase1_stop env_model "$ENV_FILE" "the PR unit runs as User=root but ${ENV_FILE} has PRIVILEGE_HELPERS_ENABLED=true (requires non-root). Update .env or the unit so they agree, then re-run."
fi
# .env values the bot normalises or refuses: MTPROTO_SECRET's format, the
# subscription's two ports (settings_env_phase1 above).
settings_env_phase1 "$WT"

# Model-switch gate ---------------------------------------------------------
if [[ -n "$INSTALLED_USER" && "$INSTALLED_USER" != "$INCOMING_USER" ]]; then
  if [[ "$ALLOW_MODEL_SWITCH" != "1" ]]; then
    phase1_stop model_switch "$SYSTEM_UNIT" "model switch ${INSTALLED_USER} -> ${INCOMING_USER} is NOT a backward-compatible deploy. Migrate the host first, then re-run with ALLOW_MODEL_SWITCH=1. This script never migrates the host."
  else
    warn "ALLOW_MODEL_SWITCH=1: verifying target-model preconditions before stopping the bot"
    if [[ "$MODE" == "helper-nonroot" ]]; then
      python3 -I "$WT/deploy/check-nonroot-helper-mode.py" --mode pre-start --repo "$APP_DIR" \
        --unit "$WT/deploy/vpn-bot.service" --sudoers "$SUDOERS_FILE" --db "$DB_PATH" \
        || phase1_stop nonroot_setup "" "target helper-nonroot preconditions are not met — run deploy/setup-nonroot-helper-mode.sh first"
    elif [[ "$INCOMING_USER" != "root" ]]; then
      phase1_stop model_switch "$SYSTEM_UNIT" "target api-root requires User=root in the incoming unit"
    fi
  fi
fi

# Universal unit / sudoers asserts (both models) ----------------------------
log "systemd-analyze verify (advisory) on incoming unit"
sa_out="$(systemd-analyze verify "$WT/deploy/vpn-bot.service" 2>&1)" || true
if [[ -n "$sa_out" ]]; then
  # grep reads to EOF (no `-q`, output discarded): an error keyword on an early
  # line of multi-line verify output must not SIGPIPE the printf and let a broken
  # unit slip through as "clean" under pipefail.
  if printf '%s\n' "$sa_out" | grep -iE 'Unknown lvalue|Invalid|Failed to parse|not a valid' >/dev/null; then
    printf '%s\n' "$sa_out" >&2
    phase1_stop unit_invalid deploy/vpn-bot.service "systemd-analyze verify reported errors in deploy/vpn-bot.service"
  else
    warn "systemd-analyze verify warnings (advisory, not fatal):"; printf '%s\n' "$sa_out" >&2
  fi
fi

# Hardening non-regression only makes sense within the same model.
if [[ -f "$SYSTEM_UNIT" && "$INSTALLED_USER" == "$INCOMING_USER" ]]; then
  check_hardening_regression "$SYSTEM_UNIT" "$WT/deploy/vpn-bot.service"
fi

# Audit every file in /etc/sudoers.d/, not just $SUDOERS_FILE (fix H).
log "auditing /etc/sudoers.d/ (all files, active and inert)"
check_sudoers_dir

# Mode-dependent asserts ----------------------------------------------------
if [[ "$MODE" == "helper-nonroot" ]]; then
  log "helper-nonroot pre-start validation (deploy/check-nonroot-helper-mode.py)"
  python3 -I "$WT/deploy/check-nonroot-helper-mode.py" --mode pre-start --repo "$APP_DIR" \
    --unit "$WT/deploy/vpn-bot.service" --sudoers "$SUDOERS_FILE" --db "$DB_PATH" \
    || phase1_stop nonroot_setup "" "helper-nonroot preconditions failed"
else
  log "api-root model: sudoers optional, no file-ownership checks"
fi

# Unit drift check (R3): other units are asserted but never installed here ---
# (vpn-bot.service and the hy2-auth unit are installed by this deploy: not compared;
# neither is a MANAGED_HOST_FILES source — Phase 2 installs those, gated.)
# DRIFT (a unit that exists on BOTH sides with different content) is a real
# divergence and fails at ALLOW_UNIT_DRIFT=0. A unit shipped in the repo whose
# installed file is ABSENT is NOT drift — most often it is a rename, and
# treating it as a hard-fail would sink the first real deploy. It is reported as
# INFO so the operator can reconcile names, never as a failure.
drift=()
absent=()
shopt -s nullglob
for f in "$WT"/deploy/*.service; do
  base="$(basename "$f")"
  [[ "$base" == *.example.service ]] && continue
  [[ "$base" == "$BOT_UNIT" ]] && continue
  # Installed by this deploy, under the .env name (hy2_auth_unit_phase1 below).
  [[ "$base" == "${HY2_AUTH_UNIT_SRC##*/}" ]] && continue
  # A registry unit: installed, kept in sync and restarted by Phase 2 where its feature
  # is on (MANAGED_HOST_FILES above; "would install/update" in the host-files scan).
  mh_registry_src "deploy/${base}" && continue
  # A unit of a protocol removed from the host is absent on purpose: not drift, not INFO.
  if [[ -n "$(unit_uninstalled_owner "$base")" ]]; then
    log "  ${base}: its protocol was removed from this host (uninstall marker) — not compared"
    continue
  fi
  inst="/etc/systemd/system/${base}"
  if [[ -f "$inst" ]]; then
    cmp -s "$f" "$inst" || drift+=("deploy/${base}|${inst}")
  else
    absent+=("${base} (not installed under /etc/systemd/system/)")
  fi
done
# The MTProxy managed drop-in used to be compared here too (report-only). It is a
# MANAGED_HOST_FILES entry now — gated on MTPROTO_ENABLED, installed and renamed from
# its legacy name by Phase 2 — so it is checked by host_state_phase1 below instead.
shopt -u nullglob
if [[ ${#absent[@]} -gt 0 ]]; then
  log "repo units NOT installed on this host (INFO, not drift — reconcile if this is a rename):"
  for a in "${absent[@]}"; do log "    ${a}"; done
fi
if [[ ${#drift[@]} -gt 0 ]]; then
  warn "these units changed in the PR but deploy.sh does NOT install them — apply manually:"
  for d in "${drift[@]}"; do
    src="${d%%|*}"; dst="${d##*|}"; unit="$(basename "$dst")"
    printf '    install -m0644 %s %s\n' "$src" "$dst" >&2
    printf '    systemctl daemon-reload && systemctl restart %s\n' "$unit" >&2
  done
  unit_drift_stops=0
  for d in "${drift[@]}"; do
    src="${WT}/${d%%|*}"; dst="${d##*|}"
    drift_sides unit_drift "$dst" "$dst" "$src"
    drift_allowed unit_drift "$DRIFT_HASH" "$ALLOW_UNIT_DRIFT" && continue
    unit_drift_stops=1
    deploy_stop unit_drift "$dst" "the unit $(basename "$dst") is not the repo's, and the deploy does not install it" "$DRIFT_HASH" "$DRIFT_HOST" "$DRIFT_REPO"
    deploy_stop_diff unit_drift "$DRIFT_HASH" "$dst" "$DRIFT_DIFF"
  done
  if (( unit_drift_stops == 0 )); then
    warn "ALLOW_UNIT_DRIFT=1: continuing despite the drift above"
  else
    phase1_stop_end "unit drift" "unit drift detected (set ALLOW_UNIT_DRIFT=1 to deploy vpn-bot anyway and apply the rest by hand)"
  fi
fi

# The hy2-auth unit: the deploy installs it like vpn-bot.service, under the .env name
# (see "The hy2-auth unit" above) — compared and validated here, before any mutation.
hy2_auth_unit_phase1 "$WT"

# Backend config drift (R3c): live Xray/AmneziaWG configs vs the tracked skeletons.
# Why this is a separate gate from unit drift: deploy.sh installs neither of these
# two files and never will, because the BOT rewrites them at runtime — Xray's
# config.json on every key issue/revoke (adapters/xray_config.py) and awg0.conf on
# every peer insert/remove (adapters/awg_config.py). A `cp` from the repo would
# delete live clients and peers. So the repo tracks their STRUCTURE only, and this
# check asserts that structure while excluding every bot-owned region
# (xray inbounds[*].settings.clients / realitySettings.shortIds / outbound
# sendThrough, awg marker-delimited [Peer] blocks). A finding is therefore always
# operator-owned structure, never runtime state.
#
# Read-only, and scanned against $WT (origin/main) like the unit drift above, so a
# PR that legitimately reshapes the data plane is caught here rather than after the
# restart. A backend that is not deployed on this host is NOT drift (absent-ok, same
# policy as the helpers) and the checker reports it as INFO.
BACKEND_CONFIG_RC=0
BACKEND_CONFIG_OUT=""
backend_stops=()
if [[ -f "$WT/deploy/backend-config-sync.py" ]]; then
  log "backend config drift (deploy/backend-config-sync.py check)"
  backend_stops_file="$(mktemp)" || STOP="tmp_files ${TMPDIR:-/tmp}" die "cannot create a temporary file; nothing was changed"
  BACKEND_CONFIG_OUT="$(python3 -I "$WT/deploy/backend-config-sync.py" check \
    --repo-root "$WT" --xray-config "$XRAY_CONF" --awg-config "$AWG_CONF" \
    --hysteria-config "$HYSTERIA_CONF" --stops "$backend_stops_file" 2>&1)" \
    || BACKEND_CONFIG_RC=$?
  # One "<code>|<hash>|<file>|<host>|<repo>" per backend that differs (JSON lists).
  readarray -t backend_stops < "$backend_stops_file"
  rm -f -- "$backend_stops_file"
  printf '%s\n' "$BACKEND_CONFIG_OUT" >&2
  case "$BACKEND_CONFIG_RC" in
    0) ;;
    3)
      warn "the live backend configs diverge STRUCTURALLY from the skeletons in this PR."
      warn "  decide which side is wrong — the checker cannot know — then:"
      warn "    host is wrong (repo is the intent):"
      warn "      python3 -I deploy/backend-config-sync.py install-xray --dry-run   # review, then drop --dry-run"
      warn "      systemctl restart ${XRAY_UNIT}                                 # pick the window yourself"
      warn "      # AWG has no installer: [Interface] is operator-owned, edit awg0.conf by hand"
      warn "      bash deploy/hysteria/install-config.sh                          # hy2: whole-file install"
      warn "    repo is wrong (host is the intent):"
      warn "      update deploy/xray/config.skeleton.json / deploy/awg/awg0.conf.example"
      warn "      or deploy/hysteria/config.yaml (that one is a full config, not a skeleton)"
      warn "  see docs/backend-config-sync.md for the ownership table."
      backend_stopped=0
      for d in "${backend_stops[@]}"; do
        IFS='|' read -r bs_code bs_hash bs_file bs_host bs_repo <<< "$d"
        drift_allowed "$bs_code" "$bs_hash" "$ALLOW_BACKEND_CONFIG_DRIFT" && continue
        backend_stopped=1
        deploy_stop "$bs_code" "$bs_file" "the structure of ${bs_file} is not the repo's" "$bs_hash" "$bs_host" "$bs_repo"
      done
      if (( backend_stopped == 0 && ${#backend_stops[@]} > 0 )); then
        warn "ALLOW_BACKEND_CONFIG_DRIFT=1: continuing despite the drift above"
      else
        phase1_stop_end "backend config drift" "backend config drift detected (set ALLOW_BACKEND_CONFIG_DRIFT=1 to deploy anyway)"
      fi
      ;;
    *)
      # NOT bypassable by ALLOW_BACKEND_CONFIG_DRIFT: exit 1 means the checker could
      # not reach a verdict (unparseable live config, missing skeleton). That is not
      # drift to be waived — an unreadable config.json is a broken data plane, and
      # the bot's own writer would fail on it too.
      phase1_stop config_unreadable "" "backend-config-sync.py check could not run (exit ${BACKEND_CONFIG_RC}): $(sed -n 's/^.*FAIL: //p' <<< "$BACKEND_CONFIG_OUT" | tail -n 1)"
      ;;
  esac
else
  log "backend config drift: origin/main has no deploy/backend-config-sync.py (skipped)"
fi

# Out-of-repo helper drift (R3b): read-only scan against origin/main ($WT). Unlike
# unit drift this is NOT a gate — Phase 2 closes it automatically
# (install_out_of_repo_helpers), so here we only record + report it. Helpers that
# are absent (their entry's <absent-reason>: WARP not deployed, ...) are not drift and stay silent.
# A `required` helper (one a unit names in Exec*=) that is ABSENT is listed here
# too: Phase 2 installs it, and seeing it in the report is how an operator knows a
# clean host is about to gain the helper its unit needs.
helper_drift=()
while IFS='|' read -r hd_base hd_src hd_dst hd_state hd_policy _; do
  hd_policy="${hd_policy:-absent-ok}"
  if [[ "$hd_state" == "drift" ]] || [[ "$hd_state" == "absent" && "$hd_policy" == "required" ]]; then
    helper_drift+=("${hd_base}|${hd_src}|${hd_dst}|${hd_state}")
  fi
done < <(scan_out_of_repo_helpers "$WT")
if [[ ${#helper_drift[@]} -gt 0 ]]; then
  log "out-of-repo helper drift (installed copy != origin/main, or a required helper is missing) — Phase 2 will refresh these automatically:"
  for hd in "${helper_drift[@]}"; do
    IFS='|' read -r hd_base _ hd_dst hd_state <<< "$hd"
    log "    ${hd_base} -> ${hd_dst} (${hd_state})"
  done
fi

# Host files as code (MANAGED_HOST_FILES): scan against origin/main ($WT), validate
# every candidate Phase 2 would install, show the diff of every drift, and stop here
# — before any mutation — on a refused candidate, a retired file something still
# names, a differing legacy drop-in or an ssh change without ALLOW_SSH_CHANGE=1.
# Then the informational scans: files nothing accounts for, modified dpkg conffiles.
# The SSH port (SSH_PORT in .env): the plan the two render=ssh-port host files are
# rendered from — before the host-file scan. A refusal stops here, nothing changed.
ssh_port_phase1 "$WT"
mh_ssh_comment_steps "$WT"
host_state_phase1 "$WT"

# Host invariants: would the repo's host state be IN EFFECT once Phase 2 is done? A
# BEATEN/MISMATCH, or a LATENT on an sshd auth key nobody accepted, stops here.
host_invariants_phase1 "$WT"

# UFW (the UFW block at the top): the set Phase 2 applies, from the checkout — after the
# SSH port plan, whose listen set is its ssh part. Stops on a refused plan, a missing
# ufw or a public listener that is neither allowed nor declared closed.
ufw_phase1 "$WT"

# systemd-networkd foreign-rule guard (informational, never fatal). Keeps the WARP
# `ip rule`s alive across a networkd (re)start. The drop-in itself is a
# MANAGED_HOST_FILES entry (class networkd) now, so Phase 2 installs it; this only
# says whether the RUNNING networkd has it — it takes effect at networkd's next
# (re)start, which the deploy never forces. WARP is modular: never a gate.
nwd_live_msg="$(networkd_foreign_rules_ok)" && nwd_live_rc=0 || nwd_live_rc=$?
if (( nwd_live_rc == 0 )); then
  log "systemd-networkd foreign-rule guard: ${nwd_live_msg}"
else
  warn "systemd-networkd foreign-rule guard: ${nwd_live_msg}"
  warn "  a networkd restart could flush WARP's ip rules (2026-07-24 incident); Phase 2 installs"
  warn "  ${NETWORKD_DROPIN_DST} from the registry (see the host files above) — effective at networkd's next start"
fi

# All-in-one subscription endpoint (informational, never fatal). The unit is a
# MANAGED_HOST_FILES entry (gate=SUBSCRIPTION;enable=new): Phase 2 installs a missing
# one and starts it the first time. This only tells the operator what the host is
# actually running; a missing unit or a closed port never blocks a deploy.
SUB_LIVE_MSG="$(subscription_endpoint_status)" && SUB_LIVE_RC=0 || SUB_LIVE_RC=$?
if (( SUB_LIVE_RC == 0 )); then
  log "subscription endpoint: ${SUB_LIVE_MSG}"
else
  warn "subscription endpoint: ${SUB_LIVE_MSG}"
  warn "  a missing unit: Phase 2 installs and starts it (enable=new); one installed but stopped stays stopped (systemctl enable --now ${SUBSCRIPTION_UNIT%.service} starts it)"
fi

# UNIT_SET assembly + classification + pre-state snapshot (see assemble_unit_set).
assemble_unit_set
if [[ ${#skipped[@]} -gt 0 ]]; then
  log "units not installed (skipped from the health check): ${skipped[*]}"
fi
if [[ ${#UNINSTALLED_UNITS[@]} -gt 0 ]]; then
  log "protocols removed from this host ($(uninstalled_protocols)) — their units are not watched: $(printf '%s ' "${UNINSTALLED_UNITS[@]%%|*}")"
fi

# Sidecar pre-states, taken HERE with the rest of the pre-states and before any
# mutation: Phase 2 restarts a sidecar only if it was active on the host as the
# deploy found it (see restart_sidecar_units).
snapshot_sidecar_units
for _sc in "${SIDECAR_UNITS[@]}"; do
  log "sidecar ${_sc}: ${SIDECAR_PRE_ACTIVE[$_sc]} before deploy"
done
unset _sc

# --------------------------------------------------------------------------- #
# PHASE1_ONLY report — consolidate every Phase 1 fact an operator must vet on a
# new host before any mutation is permitted. Reads only globals populated above.
# --------------------------------------------------------------------------- #
phase1_report() {
  printf '\n===== PHASE 1 REPORT (PHASE1_ONLY=1 — no mutations performed) =====\n'

  local head_sha uptodate=""
  head_sha="$(git rev-parse --short HEAD)"
  [[ "$head_sha" == "$TAG" ]] && uptodate=" (already up to date)"
  printf '  checkout          : %s -> origin/main %s%s\n' "$head_sha" "$TAG" "$uptodate"
  printf '  %s\n' "$(branch_report_line)"
  printf '  tests             : %s\n' "$PHASE1_TESTS_LINE"
  printf '  %s\n' "$(phase1_mem_report_line)"
  printf '  database          : %s\n' "$DB_MIGRATION_LINE"
  printf '  ssl/certifi       : live venv (current deps): %s\n' "${SSL_PROBE_PRE:-<not probed>}"
  printf '                      Phase 2 probes the NEW deps right after pip install, before vpn-bot starts;\n'
  printf '                      a failure rolls back (.venv <- .venv.prev, tree -> PREV_SHA)\n'

  # --- Model detection: MODE and the exact facts it was derived from ---
  local basis="helper-nonroot"
  [[ "$INCOMING_USER" == "root" ]] && basis="api-root"
  printf '\n  --- Model detection (MODE + basis) ---\n'
  printf '    incoming User  (origin/main deploy/vpn-bot.service) : %s\n' "$INCOMING_USER"
  printf '    installed User (%s) : %s\n' "$SYSTEM_UNIT" "${INSTALLED_USER:-<none> (fresh install)}"
  printf '    .env XRAY_APPLY_MODE                                : %s\n' "${XRAY_APPLY_MODE:-<unset>}"
  printf '    .env PRIVILEGE_HELPERS_ENABLED                      : %s\n' "${PRIV_HELPERS:-<unset>}"
  printf '    => detected MODE : %s  (basis: incoming User=%s => %s)\n' "$MODE" "$INCOMING_USER" "$basis"

  # --- Pre-flight compatibility matrix (reaching here means it passed) ---
  printf '\n  --- Pre-flight compatibility matrix (incoming unit vs .env) ---\n'
  printf '    XRAY_APPLY_MODE=api       : %s\n' "$api"
  printf '    PRIVILEGE_HELPERS_ENABLED : %s\n' "$helpers"
  printf '    result                    : PASS (no api+helpers clash, no api/non-root clash)\n'

  # --- Model-switch gate ---
  printf '\n  --- Model-switch gate ---\n'
  if [[ -n "$INSTALLED_USER" && "$INSTALLED_USER" != "$INCOMING_USER" ]]; then
    printf '    switch %s -> %s : ALLOW_MODEL_SWITCH=%s, target preconditions verified above\n' \
      "$INSTALLED_USER" "$INCOMING_USER" "$ALLOW_MODEL_SWITCH"
  else
    printf '    no switch (installed and incoming User match, or fresh install)\n'
  fi

  # --- Unit drift: diverged units + ready-to-run apply commands ---
  printf '\n  --- Unit drift (PR deploy/*.service units deploy.sh does NOT install) ---\n'
  if [[ ${#drift[@]} -gt 0 ]]; then
    printf '    %d unit(s) differ from the host — apply by hand:\n' "${#drift[@]}"
    local d src dst unit
    for d in "${drift[@]}"; do
      src="${d%%|*}"; dst="${d##*|}"; unit="$(basename "$dst")"
      printf '      install -m0644 %s %s\n' "$src" "$dst"
      printf '      systemctl daemon-reload && systemctl restart %s\n' "$unit"
    done
    [[ "$ALLOW_UNIT_DRIFT" == "1" ]] && printf '    (ALLOW_UNIT_DRIFT=1 set — a real deploy would continue past this)\n'
  else
    printf '    none (shipped deploy/*.service units match the host, or are not installed there)\n'
  fi

  # --- Backend config drift: configs deploy.sh never installs ---
  printf '\n  --- Backend config drift (live Xray/AWG/Hysteria2 structure vs tracked files) ---\n'
  if [[ -n "$BACKEND_CONFIG_OUT" ]]; then
    printf '%s\n' "$BACKEND_CONFIG_OUT" | sed 's/^/    /'
    if [[ "$BACKEND_CONFIG_RC" == "3" ]]; then
      printf '    host is wrong -> python3 -I deploy/backend-config-sync.py install-xray --dry-run  (then without)\n'
      printf '                     bash deploy/hysteria/install-config.sh                        (hy2, whole file)\n'
      printf '    repo is wrong -> update deploy/xray/config.skeleton.json, deploy/awg/awg0.conf.example\n'
      printf '                     or deploy/hysteria/config.yaml (a full config, not a skeleton)\n'
      printf '    AWG has no installer on purpose: [Interface] is operator-owned, edit awg0.conf by hand\n'
      [[ "$ALLOW_BACKEND_CONFIG_DRIFT" == "1" ]] && printf '    (ALLOW_BACKEND_CONFIG_DRIFT=1 set — a real deploy would continue past this)\n'
    fi
  else
    printf '    not checked (origin/main ships no deploy/backend-config-sync.py)\n'
  fi

  # --- Out-of-repo helper drift: closed automatically by Phase 2 (no gate) ---
  printf '\n  --- Out-of-repo helper drift (/usr/local/sbin copies vs origin/main) ---\n'
  if [[ ${#helper_drift[@]} -gt 0 ]]; then
    # shellcheck disable=SC2016  # the backticks are literal text in the report
    printf '    %d helper(s) differ from origin/main (or are a missing `required` helper) — a REAL deploy refreshes them itself:\n' "${#helper_drift[@]}"
    local hrow hbase hsrc hdst
    for hrow in "${helper_drift[@]}"; do
      IFS='|' read -r hbase hsrc hdst _ <<< "$hrow"
      printf '      install -o root -g root -m 0755 %s %s\n' "$hsrc" "$hdst"
    done
    printf '    (no override knob needed — Phase 2 install_out_of_repo_helpers closes this,\n'
    printf '     and restarts %s when its helper changed and it was active.)\n' "$WARP_ROUTES_UNIT"
  else
    printf '    none (installed helpers match origin/main, or WARP is not deployed on this host)\n'
  fi

  # --- The SSH port (SSH_PORT): the plan the ssh files are rendered from ---
  ssh_port_report_block
  # --- Host files as code (MANAGED_HOST_FILES) + files nothing accounts for ---
  host_state_report_block
  # --- Host invariants: is it in effect (scripts/vpn-bot-host-check) ---
  host_invariants_report_block
  # --- UFW: the set Phase 2 applies (scripts/vpn-bot-ufw-apply plan) ---
  ufw_report_block

  # --- UNIT_SET: per-unit class + LoadState/ActiveState + is-enabled ---
  printf '\n  --- UNIT_SET (watched for an active-state regression across a deploy) ---\n'
  local u class disp t via
  for u in "${UNIT_SET[@]}"; do
    if [[ "$u" == "$BOT_UNIT" ]]; then
      printf '    %-40s %-16s %-18s is-enabled=%s\n' "$u" "bot-unit" \
        "$(unit_states "$u")" "$(systemctl is-enabled "$u" 2>/dev/null || true)"
      continue
    fi
    class="${U_CLASS[$u]:-}"
    if [[ -z "$class" ]]; then
      printf '    %-40s %-16s %-18s (not loaded — skipped)\n' "$u" "not-loaded" "$(unit_states "$u")"
      continue
    fi
    case "$class" in
      regular)          disp="normal" ;;
      state-only)       disp="state-only" ;;
      timer)            disp="timer-backed" ;;
      oneshot-no-timer) disp="oneshot-no-timer" ;;
      *)                disp="$class" ;;
    esac
    t="${U_TARGET[$u]}"; via=""
    [[ "$t" != "$u" ]] && via=" (via ${t})"
    printf '    %-40s %-16s %-18s is-enabled=%s%s\n' "$u" "$disp" \
      "$(unit_states "$t")" "${U_PRE_ENABLED[$u]}" "$via"
  done

  # --- All-in-one subscription endpoint (drift-installed, gated by .env) ---
  printf '\n  --- Subscription endpoint (%s — MANAGED_HOST_FILES, gate=SUBSCRIPTION;enable=new) ---\n' "$SUBSCRIPTION_UNIT"
  printf '    %s\n' "${SUB_LIVE_MSG:-<not checked>}"
  if (( ${SUB_LIVE_RC:-0} != 0 )); then
    printf '      a missing unit: Phase 2 installs and starts it; installed but stopped: left so\n'
    printf '      (systemctl enable --now %s; its public port is in the UFW set)\n' "${SUBSCRIPTION_UNIT%.service}"
  fi

  # --- Sidecars: units running the same code, restarted by Phase 2 ---
  # Pre-state is what decides; a deploy restarts only what it found active, and
  # never installs, enables or starts either unit (drift policy unchanged).
  printf '\n  --- Sidecar units (same code, own units — Phase 2 restarts them) ---\n'
  local sc pre act
  for sc in "${SIDECAR_UNITS[@]}"; do
    pre="${SIDECAR_PRE_ACTIVE[$sc]:-absent}"
    case "$pre" in
      active) act="would be restarted by Phase 2" ;;
      absent) act="skipped (absent — install by hand or leave it off)" ;;
      *)      act="skipped (not active — left as it is)" ;;
    esac
    printf '    %-40s %-12s %s\n' "$sc" "$pre" "$act"
  done

  # --- Modular protocols (backend units derived from .env) ---
  # A disabled protocol whose unit is absent is a NORMAL, expected state — INFO,
  # never a config error. Only *enabled but not loaded* is a real breakage (WARN).
  printf '\n  --- Modular protocols (backend units derived from .env) ---\n'
  local i lbl gate on unit states
  for i in "${!PROTO_UNIT[@]}"; do
    lbl="${PROTO_LABEL[$i]}"; gate="${PROTO_GATE[$i]}"; on="${PROTO_ON[$i]}"; unit="${PROTO_UNIT[$i]}"
    states="$(unit_states "$unit")"
    printf '    %-15s %-30s %-18s %s\n' "$lbl" "$unit" "$states" "$(classify_proto "$lbl" "$gate" "$on" "$unit")"
  done

  # --- Protocols removed from the host (deploy/helpers/vpn-bot-protocol-uninstall) ---
  printf '\n  --- Protocols removed from this host (%s) ---\n' "$UNINSTALL_MARKER_DIR"
  local removed_protos
  removed_protos="$(uninstalled_protocols)"
  if [[ -n "$removed_protos" ]]; then
    printf '    removed: %s\n' "$removed_protos"
    local uu
    for uu in "${UNINSTALLED_UNITS[@]}"; do
      printf '    %-40s left out of UNIT_SET (%s removed)\n' "${uu%%|*}" "${uu##*|}"
    done
    printf '    (their host files, helpers and WARP oneshots are skipped too; a reinstall removes the marker)\n'
  else
    printf '    none\n'
  fi

  # --- Data-plane units from managed-units.list (not loaded => WARN, not fatal) ---
  printf '\n  --- managed-units.list (data-plane units with no .env variable) ---\n'
  if [[ ${#MANAGED_LIST[@]} -gt 0 ]]; then
    for u in "${MANAGED_LIST[@]}"; do
      if [[ -n "$(unit_uninstalled_owner "$u")" ]]; then
        printf '    %-40s %-18s INFO: %s removed from this host (uninstall marker) — not watched\n' \
          "$u" "$(unit_states "$u")" "$(unit_uninstalled_owner "$u")"
      elif unit_exists "$u"; then
        printf '    %-40s %-18s OK\n' "$u" "$(unit_states "$u")"
      else
        printf '    %-40s %-18s WARN: listed but not loaded (typo, rename, or removed?)\n' "$u" "$(unit_states "$u")"
      fi
    done
  else
    printf '    (none listed)\n'
  fi

  # --- The hy2-auth unit: installed by the deploy under its .env name ---
  printf '\n  --- hy2-auth unit (%s -> %s, HYSTERIA2_AUTH_SERVICE_NAME) ---\n' "$HY2_AUTH_UNIT_SRC" "${HY2_AUTH_UNIT_DST:-?}"
  printf '    %s: %s\n' "${HY2_AUTH_UNIT_STATE:-?}" "$(hy2_auth_unit_state_text)"

  # --- Repo units not installed on the host (INFO, from the drift check) ---
  printf '\n  --- Repo deploy/*.service units NOT installed on this host (INFO, not drift) ---\n'
  if [[ ${#absent[@]} -gt 0 ]]; then
    local a
    for a in "${absent[@]}"; do
      printf '    %s\n' "$a"
    done
    printf '    (if any of these is a rename, reconcile host/repo names — not fatal)\n'
  else
    printf '    none\n'
  fi

  # --- REVERSE CHECK: services RUNNING on the host but NOT in UNIT_SET ---
  # This is the real defence against a rename/typo: anything the host is actually
  # running that we are NOT watching is loud. Expected to be EMPTY after fix B.
  printf '\n  --- Running-but-not-watched (rename / config-gap detector) ---\n'
  local unwatched x
  readarray -t unwatched < <(running_not_watched)
  if [[ ${#unwatched[@]} -gt 0 ]]; then
    printf '  ##############################################################################\n'
    for x in "${unwatched[@]}"; do
      printf '  ## RUNNING but NOT WATCHED: %-45s ##\n' "$x"
    done
    printf '  ## a rename or a gap in the config — reconcile before deploying              ##\n'
    printf '  ##############################################################################\n'
  else
    printf '    none — every running vpn/xray/awg/warp/hy2/proxy service is in UNIT_SET. OK\n'
  fi

  # --- MTProxy managed drop-in (both filename spellings probed) ---
  printf '\n  --- MTProxy managed drop-in (%s.service.d/) ---\n' "$MTPROTO_SERVICE_NAME_V"
  if [[ -n "$MTPROXY_DROPIN_FOUND" ]]; then
    printf '    found : %s\n' "$MTPROXY_DROPIN_FOUND"
  else
    printf '    found : none (looked for vpn-bot-managed.conf and legacy vpnbot-managed.conf)\n'
  fi
  printf '    (managed as a host file, gated on MTPROTO_ENABLED — see Host files above)\n'

  # --- WARP rollback-path facts (verify BEFORE a rollback would need them) ---
  printf '\n  --- WARP rollback-path data-plane facts (verified now, pre-emptively) ---\n'
  printf '    WARP_IFACE : %s\n' "$WARP_IFACE"
  printf '    WARP_SRCS  : %s\n' "${WARP_SRCS[*]}"
  local fwmark tbl warp_msg warp_rc src
  if command -v awg >/dev/null 2>&1; then
    fwmark="$(awg show "$WARP_IFACE" fwmark 2>/dev/null || true)"
  else
    fwmark=""; printf '    (awg not found on host — fwmark undetermined)\n'
  fi
  if [[ -n "$fwmark" && "$fwmark" != "off" && "$fwmark" =~ ^(0x[0-9a-fA-F]+|[0-9]+)$ ]]; then
    tbl=$(( fwmark ))
    printf '    awg fwmark : %s (hex ok) -> WARP routing table (decimal) : %s\n' "$fwmark" "$tbl"
  else
    printf '    awg fwmark : %s -> WARP routing table : UNDETERMINED (rollback cannot verify WARP)\n' "${fwmark:-<none>}"
  fi
  if command -v ip >/dev/null 2>&1; then
    for src in "${WARP_SRCS[@]}"; do
      # grep reads to EOF (no `-q`, output discarded): an early match must not
      # SIGPIPE `ip rule show` and mis-report a present rule as ABSENT under pipefail.
      if ip rule show 2>/dev/null | grep -F "from ${src}" >/dev/null; then
        printf '    ip rule from %-16s : present\n' "$src"
      else
        printf '    ip rule from %-16s : ABSENT\n' "$src"
      fi
    done
  else
    printf '    (ip not found on host — rules undetermined)\n'
  fi
  warp_msg="$(warp_dataplane_ok)" && warp_rc=0 || warp_rc=$?
  if (( warp_rc == 0 )); then
    printf '    rollback WARP check : PASS (%s)\n' "$warp_msg"
  else
    printf '    rollback WARP check : NOT VERIFIED (%s)\n' "$warp_msg"
    printf '                          if a rollback restarts AWG, WARP may need manual reapply\n'
  fi

  # --- systemd-networkd foreign-rule guard (informational, never fatal) ---
  # If networkd is ever (re)started with ManageForeignRoutingPolicyRules=yes it
  # flushes the WARP `ip rule`s it did not create (the 2026-07-24 incident). The
  # tracked drop-in deploy/networkd/10-keep-foreign-rules.conf prevents that; this
  # reports whether it is installed AND active in the effective networkd config.
  printf '\n  --- systemd-networkd foreign-rule guard (keeps WARP ip rules alive) ---\n'
  printf '    tracked drop-in : %s\n' "$NETWORKD_DROPIN_SRC"
  printf '    host drop-in    : %s\n' "$NETWORKD_DROPIN_DST"
  local nwd_msg nwd_rc
  nwd_msg="$(networkd_foreign_rules_ok)" && nwd_rc=0 || nwd_rc=$?
  if (( nwd_rc == 0 )); then
    printf '    status          : OK (%s)\n' "$nwd_msg"
  else
    printf '    status          : INFO (%s)\n' "$nwd_msg"
    printf '                      managed: Phase 2 installs it (MANAGED_HOST_FILES, class networkd — see Host files);\n'
    printf '                      it takes effect at the next systemd-networkd start, which the deploy never forces\n'
  fi

  # --- Post-deploy log scan visibility (bot.log is the PRIMARY source) ---
  # Prove the scanner can actually see content: list the files it would read with
  # sizes, and run the same error regex over the last 7 days of bot.log so the
  # operator sees a live match count instead of trusting a silent green.
  printf '\n  --- Post-deploy log scan source (%s) ---\n' "$LOG_DIR"
  local lf
  for lf in "$BOT_LOG" "${BOT_LOG}.1" "${BOT_LOG}.1.gz"; do
    if [[ -f "$lf" ]]; then
      printf '    scan file : %-40s %s bytes\n' "$lf" "$(file_size "$lf")"
    fi
  done
  local cutoff recent nmatch
  cutoff="$(date -d '7 days ago' '+%Y-%m-%d' 2>/dev/null || true)"
  if [[ -f "$BOT_LOG" && -n "$cutoff" ]]; then
    recent="$(awk -v c="$cutoff" 'substr($0,1,10) >= c' "$BOT_LOG" 2>/dev/null || true)"
    nmatch="$(printf '%s\n' "$recent" | grep -Ec "$LOG_ERR_RE" || true)"
    printf '    bot.log ERROR/CRITICAL/Traceback matches (last 7 days, pre-allowlist) : %s\n' "${nmatch:-0}"
    if [[ "${nmatch:-0}" != "0" ]]; then
      printf '    up to 3 examples:\n'
      print_log_scan_examples "$recent" 3
    fi
  else
    printf '    (bot.log absent or date unavailable — cannot sample last 7 days)\n'
  fi

  printf '\n===================================================================\n'
}

# --------------------------------------------------------------------------- #
# PHASE1_ONLY exit — print the full report and stop before any mutation.
# --------------------------------------------------------------------------- #
if [[ "$PHASE1_ONLY" == "1" ]]; then
  phase1_report
  phase1_stamp_write
  log "PHASE1_ONLY=1: Phase 1 complete; NOT entering Phase 2 (no systemctl stop, no mutations)."
  deploy_result_ok
  exit 0
fi

# =========================================================================== #
# PHASE 2 — mutate (traps armed)
# =========================================================================== #
step backup
PREV_SHA="$(git rev-parse HEAD)"
SCHEMA_BEFORE="$(schema_version)"
log "PREV_SHA=${PREV_SHA} schema_version(before)=${SCHEMA_BEFORE}"

arm_interim                 # a failure now (or SIGINT/TERM/HUP) just restarts the bot
log "stopping vpn-bot for a consistent backup"
systemctl stop "$BOT_UNIT"

# make_stage_dir / stage_path / stage_db_snapshot / create_backup_archive live
# above the DEPLOY_SELFTEST seam so the archive-shape tests can drive them; they
# are what keeps a 0700 "./" member and a root:root 0644 vpn.db out of the archive.
STAGE="$(make_stage_dir)"
manifest=()
stage_db_snapshot
stage_path "$SYSTEM_UNIT"
# The hy2-auth unit file Phase 2 may install (absent before = removed by the rollback).
[[ "$HY2_AUTH_UNIT_STATE" == "off" ]] || stage_host_paths "$HY2_AUTH_UNIT_DST"
stage_path "$ENV_FILE"
stage_path "$XRAY_CONF"
stage_path "$AWG_CONF"
stage_path "$MTPROXY_DIR"
# Every host file Phase 2 may create, change or remove (MANAGED_HOST_FILES): staged
# into the same archive, and put back — or removed again — by host_files_rollback.
readarray -t _mh_paths < <(managed_host_stage_paths)
# Every helper of this role too: install_out_of_repo_helpers replaces them, and the
# rollback puts the old copies back (or removes one that was not there).
readarray -t _helper_paths < <(role_helper_dsts)
stage_host_paths "${_mh_paths[@]}" "${_helper_paths[@]}" "$(ssh_port_state_path)"
unset _mh_paths _helper_paths

ARCHIVE="${BACKUP_DIR}/backup-${TAG}-$(date +%Y%m%dT%H%M%S).tar.gz"
create_backup_archive "$ARCHIVE"
log "backup archive ${ARCHIVE}"

# Verify the archive lists every file that actually existed at backup time.
[[ -s "$ARCHIVE" ]] || { warn "backup archive is empty"; false; }
listing="$(tar -tzf "$ARCHIVE")"
for entry in "${manifest[@]}"; do
  # grep reads to EOF (no `-q`, output discarded): an early match in a many-file
  # archive listing must not SIGPIPE the printf and wrongly report a present entry
  # "missing" under pipefail — here that false miss would trigger a spurious rollback.
  printf '%s\n' "$listing" | grep -F "$entry" >/dev/null || { warn "backup archive is missing ${entry}"; false; }
done
log "backup verified (${#manifest[@]} entries)"
# What the archive holds (PREV_SHA, its schema) for the version rollback; best effort.
backup_meta_write "$ARCHIVE" "$PREV_SHA" "${SCHEMA_BEFORE:-}" deploy "$TAG"

arm_rollback                # from here, any failure triggers full rollback()
step install

# DEPLOY_SHA, not origin/main: the ref may have moved since Phase 1 tested this commit.
log "advancing working tree to origin/main as fetched (${TAG}) on local branch ${DEPLOY_BRANCH}"
pin_tree_to_main "$DEPLOY_SHA"

log "snapshotting venv to ${VENV_PREV} (file-level, for a network-independent rollback)"
rm -rf "$VENV_PREV"
cp -a "$VENV" "$VENV_PREV"
VENV_SNAPSHOT_DONE=1

log "installing prod dependencies (hash-checked: constraints-hashed.txt)"
install_prod_deps
"${VENV}/bin/pip" check
# The TLS context the bot builds on its first request, on the NEW deps — before any
# other mutation and long before the bot starts. The venv is already replaced here, so
# a failure is rollback_now (.venv <- .venv.prev); see assert_venv_ssl.
assert_venv_ssl

# Refresh out-of-repo privileged helpers from the freshly-advanced tree. This is
# the structural fix for the /usr/local/sbin drift: the checkout above updated the
# tracked source but not the installed copy, so without this step a fixed helper
# would keep running stale (the vpn-bot-warp-routes incident). Done here, right
# before the unit install, so the helper the units execute is current before any
# unit is (re)started. Restarting warp-routes may run its idle-tolerant self-check;
# a skipped data-plane probe does NOT fail the deploy (see the function).
#
# ORDER IS LOAD-BEARING — DO NOT MOVE THIS BELOW THE UNIT INSTALL/START: the
# `required` helpers include /usr/local/sbin/vpn-bot-db-perms, which
# deploy/vpn-bot.service names in ExecStartPre=. Installing it after the start
# would fail the unit with 203/EXEC on any host that does not already have it.
install_out_of_repo_helpers

# The account mtproxy runs as (Phase 1 printed it): created before the managed
# drop-in below can restart the proxy onto it.
ensure_mtproxy_run_user

# UFW: the state a rollback restores — saved before anything below may touch the
# firewall (the SSH port opens its new port first).
ufw_phase2_save

# Host files as code (MANAGED_HOST_FILES): install, repair and retire from the
# advanced tree, run each class's post-action for what actually changed, rescan.
# Validated in Phase 1; every path is in the archive; a failure rolls back. The SSH
# port around it: the firewall opens a new port first, the state file follows.
ssh_port_phase2_pre
install_managed_host_files
ssh_port_phase2_post

# UFW: the set as Phase 1 planned it, then the listener check (a failure rolls back).
ufw_phase2_apply

hy2_auth_unit_install
log "installing ${BOT_UNIT} from deploy/vpn-bot.service (verbatim)"
install -m0644 "deploy/vpn-bot.service" "$SYSTEM_UNIT"
systemctl daemon-reload

# Host invariants on the host as this deploy left it, before the bot starts: a repo
# value that is not in effect (BEATEN/MISMATCH) rolls back. Writes the state file the
# bot alerts from.
host_invariants_phase2 "$APP_DIR"

# Start + health poll (replaces a blind sleep) — bot_start_health_poll, shared
# with the version rollback.
bot_start_health_poll

# Post-state regression for the rest of UNIT_SET — unit_set_regression_check, and the
# helper-nonroot live post-start validation; both shared with the version rollback.
step verify
unit_set_regression_check
nonroot_post_start_check

# Schema migration gate -----------------------------------------------------
# Read the target from the JUST-CHECKED-OUT code (post `git checkout -f -B main <DEPLOY_SHA>`), then WAIT for
# migrations to actually reach it before deciding. A single read here would race
# bootstrap(): under Type=simple is-active is true before migrations run, so the
# old `>= SCHEMA_BEFORE` check read the stale pre-migration value and reported
# "30 -> 30" DEPLOY OK on a migration that had not run yet. resolve_expected_schema
# hard-fails on an ambiguous target; verify_schema_migration polls, sets
# SCHEMA_AFTER, and routes a stuck/regressed/newer schema through rollback (or a
# hard fail on an unreadable one) — never a silent rollback on a coerced 0. The
# wait also watches the unit itself: a bot crash-looping inside bootstrap() aborts
# the wait on the next poll and rolls back with the journal tail, instead of
# burning the full timeout and then reporting "schema migration did not reach N",
# which describes the symptom and hides the traceback that caused it.
resolve_expected_schema
log "deployed code targets schema_version=${SCHEMA_EXPECT}; verifying live migration"
verify_schema_migration "$SCHEMA_EXPECT"

# Shared-WAL DB ownership gate ----------------------------------------------
# Runs here (not right after start) because the schema gate above has just waited
# out the migrations, so the -wal/-shm sidecars have actually been created and are
# real evidence, not a race. vpn-bot.service's ExecStartPre helper should have made
# this a no-op; if it did not, the vpn-bot readers (vpnbot-hy2-auth,
# vpn-bot-subscription) are one restart away from "unable to open database file",
# so this is a hard fail through the normal rollback path.
log "asserting shared-WAL DB ownership (${DB_OWNER_USER}:${DB_OWNER_USER})"
db_own_msg="$(assert_db_ownership)" && db_own_rc=0 || db_own_rc=$?
if (( db_own_rc == 0 )); then
  log "  ${db_own_msg}"
else
  printf '%s\n' "$db_own_msg" | sed 's/^/    /' >&2
  rollback_now "shared-WAL DB ownership is wrong after deploy (see the lines above): the vpn-bot readers would fail with 'unable to open database file'. Expected ${DB_OWNER_USER}:${DB_OWNER_USER} on $(dirname "$DB_PATH"), ${DB_PATH} and its -wal/-shm sidecars"
fi

# Sidecar restart -----------------------------------------------------------
# The other units running this same checkout (subscription endpoint, hy2-auth)
# hold the deployed code in memory, so without this a PR touching their packages
# ships to vpn-bot only and the report stays green about the half that did not
# move. Runs HERE, deliberately: vpn-bot is confirmed active above (a deploy that
# cannot even start the bot must not go on to bounce the sidecars), and the
# shared-WAL ownership gate immediately above has just passed — these processes
# open the same vpn.db, and a restart on a wrong-owner DB is exactly the restart
# that turns that latent fault into "unable to open database file".
log "restarting sidecar units that were active before the deploy"
restart_sidecar_units
# A unit of an optional feature this run installed for the first time (opts enable=new).
mh_enable_new_services

# Log scan for this run only — post_start_log_scan, shared with the version rollback.
post_start_log_scan

# Optional PR-specific hook -------------------------------------------------
HOOK="scripts/hooks/${TAG}.sh"
if [[ -f "$HOOK" ]]; then
  log "running PR hook ${HOOK}"
  bash "$HOOK" || rollback_now "PR hook ${HOOK} failed"
fi

# Success -------------------------------------------------------------------
rm -rf "$VENV_PREV"
rotate_backups
disarm
# disarm() is a function, and a function cannot CLEAR the ERR trap of its caller
# (bash restores the trap it had on entry when the function leaves it unset), so
# the rollback trap would stay armed through the report below. Clear it here.
trap - ERR INT TERM HUP
# The SSH port after the deploy (never a rollback): close the old port of a finished
# migration, or look for the proof of one in phase 1 right away.
ssh_port_after_deploy
ufw_after_deploy
# Local branches already merged into origin/main (never a rollback, never -D).
delete_merged_branches

cat <<EOF

===== DEPLOY OK =====
  model            : ${MODE}
  deployed         : ${PREV_SHA} -> ${TAG} (local branch ${DEPLOY_BRANCH})
  schema_version   : ${SCHEMA_BEFORE} -> ${SCHEMA_AFTER} (target ${SCHEMA_EXPECT})
  ssl/certifi      : ${SSL_PROBE_POST:-not probed}
  backup           : ${ARCHIVE}
  units skipped    : ${skipped[*]:-none}
  hy2-auth unit    : $(hy2_auth_unit_report)
  removed protocols: $(uninstalled_protocols | sed 's/^$/none/')
  host files       : $(host_files_summary)
  host invariants  : $(hc_summary_text)
  ${SSH_FINAL_STATUS:-ssh port: not checked}
  ${UFW_FINAL_STATUS:-ufw: not checked}
  merged branches  : $(merged_branches_summary)
EOF
host_invariants_report_rows
# One line per sidecar (restarted / skipped), so a half-deployed host is visible
# in the same report that says DEPLOY OK. Not foldable into the heredoc above:
# the list is per-host and variable-length.
sidecar_report_block
printf '=====================\n\n'
deploy_result_ok
