# shellcheck shell=bash
#
# The outbound proxy of the CI RUNNER, not of a server — sourced by tests/e2e/run_setup_e2e.sh,
# tests/e2e/run_restore_e2e.sh and tests/e2e/run_relay_setup_e2e.sh (tests/test_e2e_runner_proxy.py
# drives it).
#
# Some GitHub-hosted ubuntu-24.04 runners run an egress-outbound-proxy.service of their own; it
# listens on 127.0.0.2:443 (next to the resolved drop-in of runner_resolved.sh). A server has
# nothing there, and xray's 0.0.0.0:443 cannot be bound beside it: the setup rightly stopped at
# xray_start with «0.0.0.0:443 is taken by something else … outbound-proxy», so these e2e jobs
# failed or passed by the runner they landed on (2026-12-22, run 51145339273). The installer keeps
# no exception: on a server a taken 443 stops the install, whoever holds it. A relay's
# installation looks at 443 too and stops for the same reason.
#
# So the runner's names go to its direct resolver first (runner_resolved_aside: the proxy is
# reached by name), then this ONE unit — its exact name, never a pattern — is stopped, 443 must be
# free, and an HTTPS request must still leave the runner; else everything is put back and the job
# stops right there, saying why.
#
# It is NOT started again after the e2e: xray holds 0.0.0.0:443 by then, the proxy could not bind
# its port, and the names must not lead to it. The rest of the job (the artifact, the logs) goes
# out directly, as on the runners without the proxy, and the VM is thrown away after the job.

# shellcheck source=tests/e2e/runner_resolved.sh
. "$(dirname "${BASH_SOURCE[0]}")/runner_resolved.sh"

RUNNER_PROXY_UNIT=egress-outbound-proxy.service
RUNNER_PROXY_PORT=443
RUNNER_PROXY_PROBE_URL=https://github.com
RUNNER_PROXY_WAIT=30   # seconds for the port to be free, and for the request to get through

runner_proxy_listeners() { ss -Hltnp "sport = :${RUNNER_PROXY_PORT}"; }

# Stop the runner's proxy (if this runner runs one). 1: it did not stop, or something listens on
# the port still, or the runner has no way out without it — the proxy and the resolved drop-in
# (<stash>) are back then. Every step returns on its own: the caller's `|| fail` turns `set -e`
# off in here.
runner_proxy_aside() {
  local stash="$1" deadline left
  if ! systemctl is-active --quiet "$RUNNER_PROXY_UNIT"; then
    echo "no ${RUNNER_PROXY_UNIT} running on this runner"
    return 0
  fi
  echo "${RUNNER_PROXY_UNIT} — the runner's own, stopped until the VM is thrown away. On port ${RUNNER_PROXY_PORT}:"
  runner_proxy_listeners | sed 's/^/  | /' || true
  runner_resolved_aside "$stash" || return 1
  # ignore-dependencies: nothing else of the runner's goes down with it.
  if ! systemctl --job-mode=ignore-dependencies stop "$RUNNER_PROXY_UNIT"; then
    echo "${RUNNER_PROXY_UNIT} did not stop — put back" >&2
    runner_proxy_back "$stash"
    return 1
  fi
  # A proxy that ends on SIGTERM with an error is no failed unit of the host under test.
  systemctl reset-failed "$RUNNER_PROXY_UNIT" 2>/dev/null || true
  deadline=$((SECONDS + RUNNER_PROXY_WAIT))
  until left="$(runner_proxy_listeners)" && [[ -z "$left" ]]; do
    if ((SECONDS >= deadline)); then
      echo "with it stopped, port ${RUNNER_PROXY_PORT} is still taken: ${left:-ss failed} — put back" >&2
      runner_proxy_back "$stash"
      return 1
    fi
    sleep 1
  done
  until curl -fsS --max-time 10 -o /dev/null "$RUNNER_PROXY_PROBE_URL"; do
    if ((SECONDS >= deadline)); then
      echo "with it stopped, ${RUNNER_PROXY_PROBE_URL} is not reached within ${RUNNER_PROXY_WAIT}s — put back" >&2
      runner_proxy_back "$stash"
      return 1
    fi
    sleep 1
  done
  echo "${RUNNER_PROXY_UNIT} stopped; port ${RUNNER_PROXY_PORT} is free and ${RUNNER_PROXY_PROBE_URL} is reached directly"
}

# The way back when it cannot be done without: the proxy first, then the names that lead to it.
runner_proxy_back() {
  systemctl start "$RUNNER_PROXY_UNIT" || echo "${RUNNER_PROXY_UNIT} did not start again" >&2
  runner_resolved_back "$1" || true
}
