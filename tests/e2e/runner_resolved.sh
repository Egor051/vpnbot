# shellcheck shell=bash
#
# The systemd-resolved drop-in of the CI RUNNER, not of a server — sourced by
# tests/e2e/run_rollback_drill_e2e.sh (tests/test_e2e_runner_resolved.py drives it).
#
# Some GitHub-hosted ubuntu-24.04 runners get /etc/systemd/resolved.conf.d/90-egress-proxy.conf
# at job start from their own egress-proxy setup (next to egress-dns-resolver.service and
# egress-outbound-proxy.service); others do not. Its `DNS=` resets the global upstreams, and it
# sorts after the repo's 10-vpn-bot.conf: vpn-bot-host-check rightly reports «BEATEN resolved
# Resolve.DNS — in effect ""», Phase 1 writes no stamp, and the drill failed or passed by the
# runner it landed on (2026-12-09, run 48310800965). An ACCEPTED entry cannot help:
# deploy/host/accepted-overrides.list accepts a LATENT, never a BEATEN, and it ships to servers.
#
# The drill tests deploy.sh's rollback, not the runner's DNS. So, like the runner's sudoers
# files, this ONE file — its exact path, never a glob — is put aside while the drill runs and
# put back at its exit; systemd-resolved is restarted without it, and the names the drill needs
# must still resolve, else it is put back and the drill stops right there, saying why.
# The check keeps no exception: on a server, this file or any other that beats 10-vpn-bot.conf
# is a BEATEN that stops the deploy — and on the runner every other drop-in still is too.
# (Once deploy.sh has run, the host resolves through deploy/host/dns/resolv.conf — 1.1.1.1,
# 8.8.8.8 directly — on every runner alike, as on a server.)

RUNNER_RESOLVED_DROPIN=/etc/systemd/resolved.conf.d/90-egress-proxy.conf
RUNNER_RESOLVED_UNIT=systemd-resolved.service
RUNNER_DNS_WAIT=30   # seconds for every name to resolve after the restart
# What must resolve once it is gone: pip's index (install.sh, Phase 1's test venv) and
# deploy.sh's own resolved probe (RESOLVED_PROBE_HOST: no answer, and the deploy rolls back).
# apt goes through the same resolver; the mock Bot API is 127.0.0.1, no name.
RUNNER_DNS_NAMES=(pypi.org files.pythonhosted.org github.com)

# Put the runner's drop-in (if this runner has one) aside into <stash>, restart resolved
# without it, and wait until every name resolves. 1: it could not be put aside, or resolved
# did not restart, or a name did not resolve — the drop-in is back in place then. Every step
# returns on its own: the caller's `|| fail` turns `set -e` off in here.
runner_resolved_aside() {
  local stash="$1" name deadline
  if [[ ! -e "$RUNNER_RESOLVED_DROPIN" && ! -L "$RUNNER_RESOLVED_DROPIN" ]]; then
    echo "no ${RUNNER_RESOLVED_DROPIN} on this runner"
    return 0
  fi
  echo "${RUNNER_RESOLVED_DROPIN} — the runner's own, put aside while the drill runs:"
  sed 's/^/  | /' "$RUNNER_RESOLVED_DROPIN" || true
  install -d -m 0700 "$stash" && mv "$RUNNER_RESOLVED_DROPIN" "$stash/" || return 1
  if ! systemctl try-restart "$RUNNER_RESOLVED_UNIT"; then
    echo "${RUNNER_RESOLVED_UNIT} did not restart without it — put back" >&2
    runner_resolved_back "$stash"
    return 1
  fi
  deadline=$((SECONDS + RUNNER_DNS_WAIT))
  for name in "${RUNNER_DNS_NAMES[@]}"; do
    until timeout 5 getent ahosts "$name" >/dev/null 2>&1; do
      if ((SECONDS >= deadline)); then
        echo "with it put aside, ${name} did not resolve within ${RUNNER_DNS_WAIT}s — put back" >&2
        runner_resolved_back "$stash"
        return 1
      fi
      sleep 1
    done
  done
  echo "${RUNNER_RESOLVED_UNIT} restarted without it; these resolve: ${RUNNER_DNS_NAMES[*]}"
}

# Put it back from <stash> and restart resolved with it; nothing when nothing was put aside.
runner_resolved_back() {
  local f="$1/${RUNNER_RESOLVED_DROPIN##*/}"
  [[ -e "$f" || -L "$f" ]] || return 0
  mv "$f" "$RUNNER_RESOLVED_DROPIN" || return 1
  systemctl try-restart "$RUNNER_RESOLVED_UNIT"
}
