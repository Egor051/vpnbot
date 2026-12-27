#!/usr/bin/env bash
#
# End-to-end check of a relay the BOT installs (docs/relay.md «The bot installs a relay») on a real
# systemd host, as root. Run by the `relay-setup-e2e` job of .github/workflows/ci.yml on a fresh
# ubuntu-24.04 runner VM; never run it on a host you care about — it changes root's password and
# authorized_keys, opens sshd to that password and installs a relay.
#
#   sudo bash tests/e2e/run_relay_setup_e2e.sh
#
# This script makes the host what a hoster hands over: root logs in by password, and a drop-in of the
# image says so. The "main server" is a network namespace with a listener on 443: an address of this
# host would keep the port busy, and the bot refuses such a server. Everything else — the bot's
# half, with its real ssh client code — is tests/e2e/drive_relay_setup.py:
#   S1. the host key without a login, its fingerprint as ssh-keygen's;
#   S2. a wrong, an expired (and renewed) and the right password; looking changes nothing;
#   S3. the hoster's line of the bot's key (a root shell) becomes one restricted line;
#   S4. an installer with another sha256 is not run; setup-clean puts authorized_keys back;
#   S5. the installation in vpn-relay-setup.service; the agent's line in place of the setup's,
#       no shell for the bot's key, no token, code or password in any log;
#   S6. hello over the pinned key, the setup's files gone;
#   S7. key-only login refused without a personal key, then closed: the password opens nothing;
#   S8. uninstall.

set -Eeuo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"
MAIN=198.51.100.10
LISTENER=""

# shellcheck source=tests/e2e/runner_proxy.sh
. "${REPO_ROOT}/tests/e2e/runner_proxy.sh"

fail() { printf 'RELAY SETUP E2E FAILURE: %s\n' "$*" >&2; exit 1; }

cleanup() {
  if [[ -n "$LISTENER" ]]; then kill "$LISTENER" 2>/dev/null || true; fi
}
trap cleanup EXIT

[[ "${EUID}" -eq 0 ]] || fail "run as root"
[[ ! -e /opt/vpn-service ]] || fail "/opt/vpn-service already exists — this must run on a fresh VM"

printf '\n=== setup: a server as a hoster hands it over, a simulated main server\n'
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=300 update -qq
apt-get -o DPkg::Lock::Timeout=300 install -y -qq --no-install-recommends openssh-client openssh-server git curl >/dev/null
# A hoster's server has nothing on 443, and the bot refuses one that does.
runner_proxy_aside "${WORK}/resolved.conf.d" \
  || fail "the runner's own ${RUNNER_PROXY_UNIT} could not be put aside"
# The server clones this checkout (file://), which belongs to the runner's user.
git config --system --add safe.directory '*'
# After the repo's own 00-vpnrelay-keyonly.conf, before the image's 50-/60- ones.
printf 'PermitRootLogin yes\nPasswordAuthentication yes\n' >/etc/ssh/sshd_config.d/01-e2e-hoster.conf
systemctl enable --now ssh.socket 2>/dev/null || systemctl enable --now ssh.service
systemctl restart ssh.service
password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(15))')"
printf 'root:%s\n' "$password" | chpasswd
mkdir -p /root/.ssh && chmod 0700 /root/.ssh
: >/root/.ssh/authorized_keys
chmod 0600 /root/.ssh/authorized_keys

ip netns add e2e-main
ip link add e2e-host type veth peer name e2e-main netns e2e-main
ip addr add 198.51.100.1/24 dev e2e-host
ip link set e2e-host up
ip -n e2e-main addr add "${MAIN}/24" dev e2e-main
ip -n e2e-main link set e2e-main up
ip -n e2e-main link set lo up
ip netns exec e2e-main python3 -m http.server 443 --bind "$MAIN" >/dev/null 2>&1 &
LISTENER="$!"
printf '%s vpn-main.e2e.test\n' "$MAIN" >>/etc/hosts
curl -fsS --retry 10 --retry-connrefused --retry-delay 1 -o /dev/null "http://${MAIN}:443/" || fail "the simulated main server does not answer"

python3 "${REPO_ROOT}/tests/e2e/drive_relay_setup.py" "$WORK" "$(git -C "$REPO_ROOT" rev-parse HEAD)" "$password"
